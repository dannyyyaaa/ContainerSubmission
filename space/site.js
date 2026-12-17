(() => {
  const frame = document.querySelector('#demo-frame');
  const direct = document.querySelector('#demo-direct');
  document.querySelectorAll('[data-demo-page]').forEach((button) => {
    button.addEventListener('click', () => {
      document.querySelectorAll('[data-demo-page]').forEach((item) => {
        item.setAttribute('aria-pressed', String(item === button));
      });
      frame.src = button.dataset.demoPage;
      direct.href = button.dataset.demoPage;
    });
  });
})();
