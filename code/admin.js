document.addEventListener('click', async (event) => {
  const button = event.target.closest('[data-copy]');
  if (!button) return;
  const input = document.getElementById(button.dataset.copy);
  if (!input) return;
  try {
    await navigator.clipboard.writeText(input.value);
    button.textContent = 'Скопировано';
    window.setTimeout(() => { button.textContent = 'Скопировать адрес'; }, 2200);
  } catch (_) {
    input.focus();
    input.select();
    button.textContent = 'Адрес выделен';
  }
});

document.querySelectorAll('dialog').forEach((dialog) => {
  const opener = document.querySelector(`[data-modal-open="${dialog.id}"]`);
  if (opener) opener.addEventListener('click', () => dialog.showModal());
  dialog.addEventListener('close', () => opener?.focus());
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) dialog.close();
  });
  if (dialog.hasAttribute('data-auto-open')) dialog.showModal();
});

document.querySelector('.filters input[name="hide_past"]')?.addEventListener('change', (event) => {
  event.currentTarget.form.requestSubmit();
});

const connectMailboxForm = document.querySelector('[data-connect-mailbox]');
if (connectMailboxForm) {
  const submit = connectMailboxForm.querySelector('button[type="submit"]');
  connectMailboxForm.addEventListener('submit', (event) => {
    if (submit.disabled) {
      event.preventDefault();
      return;
    }
    submit.disabled = true;
    submit.textContent = 'Проверяем подключение…';
  });
  window.addEventListener('pageshow', () => {
    submit.disabled = false;
    submit.textContent = 'Проверить и подключить';
  });
}
