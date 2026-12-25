/* Where the reader is, after a form on the no-build pages (2026-12-25).
 *
 * `data-address` on an element says the form took the reader somewhere else: a
 * renamed folder has a new address and the old one is gone. The address bar follows
 * by REPLACING its entry, so a reload shows the same place and Back never opens the
 * old one. A page hosted inside the app has the app's own router: it cancels
 * `page:address` and moves the address itself (`pageHost.ts`).
 *
 * Back after a reload is kept honest too. Startr Swap answers Back only when it moved
 * the address since the page loaded, so opening a folder, reloading and going Back
 * changed the address and left the folder on screen. Then the page is loaded again.
 *
 * `data-return` on a <dialog> is the id of the control that opened it. The dialog
 * arrived with a new copy of the page, so the browser no longer knows whom to give
 * the focus back to when it closes.
 *
 * ES5, listeners on the document, so a swapped page works too, and a second copy of
 * this file binds nothing twice. */
(function () {
	var html = document.documentElement;
	if (html.hasAttribute('data-place-installed')) return;
	html.setAttribute('data-place-installed', '');

	var swapOwnsBack = false;
	var at = bare(location.href);

	function bare(url) {
		return url.split('#')[0];
	}

	document.addEventListener('swap:navigate', function (event) {
		if (!event.defaultPrevented) swapOwnsBack = true; // or the app that hosts us does
	});
	window.addEventListener('popstate', function () {
		var ours = document.querySelector('main[data-swap]'); // a page of our own, not a hosted one
		if (ours && !swapOwnsBack && bare(location.href) !== at) location.reload();
	});

	function follow() {
		var el = document.querySelector('[data-address]');
		if (!el) return;
		var url = new URL(el.getAttribute('data-address'), location.href).href;
		var mine = el.dispatchEvent(
			new CustomEvent('page:address', { detail: { url: url }, bubbles: true, cancelable: true })
		);
		if (!mine) return;
		history.replaceState(history.state, '', url);
		at = bare(url);
	}
	follow(); // a form that reloaded the page
	document.addEventListener('swap:after', follow);

	// `close` does not bubble, so it is caught on the way down. A dialog that is open
	// again was only being raised to a modal.
	document.addEventListener(
		'close',
		function (event) {
			var id = event.target.getAttribute && event.target.getAttribute('data-return');
			var opener = id && !event.target.open && document.getElementById(id);
			if (opener) opener.focus();
		},
		true
	);
})();
