/* Keep fare discovery and custom-date exploration in separate workspaces. */
(function () {
  'use strict';
  let view = 'prices';
  const $ = id => document.getElementById(id);
  function sync() {
    const exploring = document.body.dataset.jpPage === 'explore';
    const tracking = document.body.dataset.jpPage === 'tracking';
    $('explore-navigation').hidden = !exploring;
    $('watch-dashboard').hidden = !exploring || view !== 'prices';
    $('explore-date-workspace').hidden = !(tracking || exploring && view === 'dates');
    document.body.dataset.exploreView = view;
    document.querySelectorAll('[data-ex-view]').forEach(button => {
      const active = button.dataset.exView === view;
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
    });
    if (exploring) {
      $('trends-copy').textContent = view === 'prices'
        ? ''
        : '選擇日期區間，用日曆、地圖或列表找航程。';
      if (view === 'dates' && !document.body.classList.contains('jp-show-advanced')) {
        document.body.classList.add('jp-show-advanced');
      }
    }
  }
  function select(next, focus = false) {
    view = next;
    sync();
    if (next === 'dates' && typeof switchView === 'function') switchView(typeof _trendView !== 'undefined' ? _trendView : 'cal');
    if (focus) $(next === 'dates' ? 'ex-dates-tab' : 'ex-prices-tab').focus();
    document.dispatchEvent(new CustomEvent('explore-workspace-change'));
  }
  function init() {
    if (!$('explore-navigation')) return;
    $('explore-navigation').addEventListener('click', event => {
      const tab = event.target.closest('[data-ex-view]');
      if (tab) select(tab.dataset.exView);
    });
    $('explore-navigation').addEventListener('keydown', event => {
      const tools = event.target.closest('.ex-tools');
      if (event.key === 'Escape' && tools?.open) {
        tools.open = false; tools.querySelector('summary').focus(); return;
      }
      if (!event.target.matches('[data-ex-view]')) return;
      if (['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) {
        event.preventDefault();
        select(event.key === 'Home' ? 'prices' : event.key === 'End' ? 'dates' : view === 'prices' ? 'dates' : 'prices', true);
      }
    });
    document.addEventListener('click', event => {
      if (!event.target.closest('.ex-tools') || event.target.closest('.ex-tools button')) document.querySelector('.ex-tools').open = false;
    });
    new MutationObserver(sync).observe(document.body, {attributes:true,attributeFilter:['data-jp-page','class']});
    sync();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
