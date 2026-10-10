function copyText(button) {
  const code = button.parentElement.querySelector('code');
  navigator.clipboard.writeText(code.textContent).then(() => {
    button.textContent = $js_copied;
    setTimeout(() => {
      button.textContent = $js_copy;
    }, 2000);
  });
}

function copyCmdItem(index) {
  const checkbox = document.getElementById(`cmd-$${index}`);

  if (!checkbox) {
    return;
  }

  navigator.clipboard.writeText(checkbox.dataset.text || '').then(() => {
    const button = checkbox.parentElement.querySelector('.copy-btn');

    if (button) {
      button.textContent = $js_copied;
      setTimeout(() => {
        button.textContent = $js_copy;
      }, 2000);
    }
  });
}

function copyAllChecked() {
  const boxes = document.querySelectorAll('.cmd-checkbox:checked');
  const texts = [];

  boxes.forEach((checkbox) => {
    if (checkbox.dataset.text) {
      texts.push(checkbox.dataset.text);
    }
  });

  const button = document.querySelector('.copy-all-btn');
  navigator.clipboard.writeText(texts.join('\n')).then(() => {
    if (button) {
      button.textContent = $js_copied_n.replace('{n}', texts.length);
      button.classList.add('copied');
      setTimeout(() => {
        button.textContent = $js_copy_all;
        button.classList.remove('copied');
      }, 2000);
    }
  });
}
