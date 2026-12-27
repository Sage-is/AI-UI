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
 * `data-from-top` in a region says a link that swapped it shows the new place from
 * its top, as a page load would: from the end of a long list it was out of sight.
 *
 * `data-stay="NAME"` is for a reader on the keyboard. A form's answer is a new copy of
 * the page, so the focus was gone and the next Tab began at the top. The control in the
 * same place among those of its name gets it back; when its row left the list, that is
 * the next row's. A menu stands for everything in it.
 *
 * A <details> named `...-menu` closes on Escape and on a press elsewhere.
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

	var byLink = false;
	document.addEventListener('swap:navigate', function (event) {
		byLink = true;
		if (!event.defaultPrevented) swapOwnsBack = true; // or the app that hosts us does
	});
	document.addEventListener('swap:after', function (event) {
		if (byLink && event.target.querySelector('[data-from-top]')) event.target.scrollIntoView();
		byLink = false;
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

	function named(name) {
		return document.querySelectorAll('[data-stay="' + name + '"]');
	}
	var back = null; // finds the control in the new copy
	document.addEventListener(
		'submit',
		function () {
			back = null;
			var from = document.activeElement;
			if (!from || !from.matches(':focus-visible')) return; // a mouse needs no way back
			var dialog = from.closest('dialog[data-return]');
			if (dialog) {
				back = function () {
					return document.getElementById(dialog.getAttribute('data-return'));
				};
				return;
			}
			var menu = from.closest('details');
			var control = (menu && menu.querySelector('summary')) || from;
			var name = control.getAttribute('data-stay');
			var at = name ? Array.prototype.indexOf.call(named(name), control) : -1;
			if (at < 0) return;
			back = function () {
				var now = named(name);
				return now[Math.min(at, now.length - 1)];
			};
		},
		true
	);
	document.addEventListener('swap:after', function () {
		var control = back && document.activeElement === document.body && back();
		if (control) control.focus({ preventScroll: true });
		back = null;
	});

	function openMenu() {
		return document.querySelector('details[name$="-menu"][open]');
	}
	document.addEventListener('click', function (event) {
		var menu = openMenu();
		// A question that a menu opened sits outside it, and gives the focus back to it.
		if (menu && !menu.contains(event.target) && !event.target.closest('[popover]')) menu.open = false;
	});
	document.addEventListener('keydown', function (event) {
		var menu = event.key === 'Escape' && openMenu();
		if (!menu || event.target.closest('[popover], dialog')) return; // those close first
		menu.open = false;
		menu.querySelector('summary').focus();
	});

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
