from pathlib import Path
from shutil import which
from subprocess import DEVNULL, TimeoutExpired, run
from tempfile import TemporaryDirectory

from necli.infrastructure.documents.pptx.engine import PptxError


def export_pdf(*, data: bytes) -> bytes:
    """Convert a presentation with an isolated LibreOffice profile"""
    executable = which(cmd="libreoffice") or which(cmd="soffice")
    if executable is None:
        raise PptxError("PDF export requires LibreOffice (libreoffice or soffice on PATH)")

    with TemporaryDirectory() as directory:
        workdir = Path(directory)
        source = workdir / "presentation.pptx"
        source.write_bytes(data=data)
        profile = (workdir / "profile").as_uri()

        try:
            process = run(
                args=[executable, f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf:impress_pdf_Export",
                      "--outdir", directory, str(source)],
                cwd=directory, stdin=DEVNULL, capture_output=True, timeout=60,
            )
        except TimeoutExpired as error:
            raise PptxError("LibreOffice PDF export timed out") from error

        output = source.with_suffix(".pdf")
        if process.returncode or not output.is_file():
            details = (process.stderr or process.stdout).decode(errors="replace").strip()
            raise PptxError(f"LibreOffice did not produce a PDF (exit {process.returncode}): {details}")

        return output.read_bytes()
