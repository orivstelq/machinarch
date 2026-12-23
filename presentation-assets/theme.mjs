const root = document.documentElement;
const button = document.querySelector('#theme');
const key = 'machinarch-presentation-theme';
function apply(dark) {
  root.dataset.theme = dark ? 'dark' : 'light';
  button.textContent = dark ? 'Alabaster Slate' : 'Control-Room Dark';
  button.setAttribute('aria-pressed', String(dark));
  document.querySelectorAll('[data-mode]').forEach(image => {
    image.src = new URL(`./${image.dataset.mode}-${dark ? 'control-room' : 'alabaster'}.png`, import.meta.url).href;
    image.closest('.full-image').href = image.src;
  });
}
button.addEventListener('click', () => {
  const dark = root.dataset.theme !== 'dark';
  apply(dark);
  try { localStorage.setItem(key, root.dataset.theme); } catch { /* Storage is optional. */ }
});
try { apply(localStorage.getItem(key) === 'dark'); } catch { apply(false); }
