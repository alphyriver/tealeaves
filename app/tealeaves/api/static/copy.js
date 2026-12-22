/* A button with data-copy="<id>" copies that element's value or text, and says Copied for a moment. */
document.addEventListener('click', e => {
  const b = e.target.closest('[data-copy]'); if (!b) return;
  const el = document.getElementById(b.dataset.copy);
  navigator.clipboard.writeText(el.value ?? el.textContent).then(() => {
    const was = b.textContent; b.textContent = 'Copied'; setTimeout(() => b.textContent = was, 1500); });
});
