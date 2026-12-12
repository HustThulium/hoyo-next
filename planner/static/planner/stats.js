(() => {
  const bars = document.querySelector('.bars');
  if (!bars) return;
  const buttons = [...bars.querySelectorAll('button')];
  const prev = document.getElementById('prev-day');
  const next = document.getElementById('next-day');
  let index = buttons.length - 1;
  prev.onclick = () => select(buttons[index-1]);
  next.onclick = () => select(buttons[index+1]);
  function select(button) {
    index = buttons.indexOf(button);
    prev.disabled = index === 0;
    next.disabled = index === buttons.length - 1;
    bars.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed','false');
    button.setAttribute('aria-pressed','true');
    for (const key of ['day','page','api','errors']) {
      document.getElementById(key).textContent = button.dataset[key];
    }
  }
  buttons.forEach((button,i) => {
    for (const event of ['pointerenter','focus','click']) {
      button.addEventListener(event, () => select(button));
    }
    button.addEventListener('keydown', event => {
      if (event.key === 'ArrowRight') buttons[i+1]?.focus();
      if (event.key === 'ArrowLeft') buttons[i-1]?.focus();
    });
  });
})();
