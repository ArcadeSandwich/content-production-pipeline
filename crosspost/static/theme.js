// Runs before the page is painted, so that neither the colours nor the menu jump.
(function () {
  const root = document.documentElement;
  root.dataset.theme = localStorage.getItem('theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  if (localStorage.getItem('side-collapsed')) root.classList.add('side-collapsed');
})();
