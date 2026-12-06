'use strict';
// Keep hardware-wallet state mounted when visiting the shared reference views.
(() => {
  const views = [['build', 'v_build'], ['explore', 'v_explore'], ['learn', 'v_learn']];
  function show(which) {
    if (!views.some(([name]) => name === which)) which = 'build';
    if (which !== 'build') stopTransfers();
    document.body.classList.toggle('explore', which === 'explore');
    document.body.classList.toggle('learn', which === 'learn');
    for (const [name, id] of views) document.getElementById(id).setAttribute('aria-selected', String(which === name));
    const url = new URL(location.href); url.searchParams.set('view', which); history.replaceState(null, '', url);
    if (which === 'build') return;
    const frame = document.getElementById(which === 'explore' ? 'ex_frame' : 'lr_frame');
    if (!frame.getAttribute('src')) frame.src = frame.dataset.src;
  }
  for (const [name, id] of views) document.getElementById(id).onclick = () => show(name);
  document.querySelector('.views').addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    const index = views.findIndex(([, id]) => id === document.activeElement.id);
    if (index < 0) return;
    event.preventDefault();
    const next = views[(index + (event.key === 'ArrowRight' ? 1 : views.length - 1)) % views.length];
    document.getElementById(next[1]).focus(); show(next[0]);
  });
  show(new URL(location.href).searchParams.get('view') || 'build');
})();
