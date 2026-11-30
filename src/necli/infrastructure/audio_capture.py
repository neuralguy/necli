import asyncio
import io
import shutil
import signal
import sys
import tempfile
import threading
import wave
from pathlib import Path


async def _stop_pipewire(*, process: asyncio.subprocess.Process) -> None:
    """Stop capture and let PipeWire finish the WAV header before reading it"""
    if process.returncode is not None:
        return

    try:
        process.send_signal(signal.SIGINT)
    except ProcessLookupError:
        await process.wait()
        return

    try:
        await asyncio.wait_for(fut=process.wait(), timeout=3)
    except asyncio.TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            await process.wait()
            return

        await process.wait()


async def _record_pipewire(*, stop: asyncio.Event, duration_seconds: int) -> bytes:
    """Capture a mono WAV through the default PipeWire input"""
    executable = shutil.which(cmd="pw-record")

    if executable is None:
        raise FileNotFoundError("pw-record")

    with tempfile.TemporaryDirectory(prefix="voice-") as directory:
        path = Path(directory) / "capture.wav"
        process = await asyncio.create_subprocess_exec(
            executable, "--rate", "16000", "--channels", "1", "--format", "s16", str(path),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        finished = asyncio.create_task(coro=process.wait())
        requested = asyncio.create_task(coro=stop.wait())

        try:
            done, _ = await asyncio.wait(
                fs=(finished, requested), timeout=duration_seconds, return_when=asyncio.FIRST_COMPLETED,
            )

            if finished in done:
                raise RuntimeError(f"pw-record stopped unexpectedly with exit code {finished.result()}")
        finally:
            requested.cancel()
            await _stop_pipewire(process=process)
            await finished

        if process.returncode not in (0, 1):
            raise RuntimeError(f"pw-record exited with code {process.returncode}")

        data = path.read_bytes()

        with wave.open(io.BytesIO(data), mode="rb") as source:
            if not source.getnframes():
                return b""

        return data


def _capture_portaudio(*, stop: threading.Event, duration_seconds: int) -> bytes:
    """Capture mono PCM without importing PortAudio before dictation is used"""
    import sounddevice

    max_pcm_bytes = 24_000_000
    pcm = bytearray()
    rate = int(sounddevice.query_devices(kind="input")["default_samplerate"])

    def receive(data, frames, time_info, status) -> None:
        """Keep only the PCM that fits within the upload budget"""
        remaining = max_pcm_bytes - len(pcm)
        pcm.extend(data[:remaining])

        if len(pcm) == max_pcm_bytes:
            stop.set()

    with sounddevice.RawInputStream(samplerate=rate, channels=1, dtype="int16", callback=receive):
        stop.wait(timeout=duration_seconds)

    if not pcm:
        return b""

    buffer = io.BytesIO()

    with wave.open(buffer, mode="wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(pcm)

    return buffer.getvalue()


async def _record_portaudio(*, stop: asyncio.Event, duration_seconds: int) -> bytes:
    """Run the blocking Windows recorder on an owned worker and join it on cancellation"""
    signal_stop = threading.Event()
    worker = asyncio.create_task(coro=asyncio.to_thread(
        _capture_portaudio, stop=signal_stop, duration_seconds=duration_seconds,
    ))
    requested = asyncio.create_task(coro=stop.wait())

    try:
        await asyncio.wait(fs=(worker, requested), return_when=asyncio.FIRST_COMPLETED)
    finally:
        requested.cancel()
        signal_stop.set()
        audio = await worker

    return audio


async def record_microphone(*, stop: asyncio.Event) -> bytes:
    """Return WAV data from the local default microphone when stopped or time runs out"""
    duration_seconds = 300

    if stop.is_set():
        return b""

    if sys.platform == "win32":
        return await _record_portaudio(stop=stop, duration_seconds=duration_seconds)

    if sys.platform.startswith("linux"):
        return await _record_pipewire(stop=stop, duration_seconds=duration_seconds)

    raise NotImplementedError("Microphone recording is unavailable on this platform")
