/* Popover shim for the no-build pages (2026-12-21).
 *
 * The `popover` and `popovertarget` attributes open a dialog with no script, in
 * browsers from 2024 on (Chrome 114, Safari 17, Firefox 125). This gives older
 * ones, back to 2020, the part the pages use: a button with `popovertarget`
 * shows, hides or toggles the element it names (`popovertargetaction`), Escape
 * and a click outside close it. A browser that has popovers does nothing here.
 *
 * Without a script and without popovers, `popover` means nothing, so the dialog's
 * content shows in the page where it stands: the add form still works.
 *
 * ES5, one listener on the document, so a dialog that arrives with a Startr Swap
 * works too, and a second copy of this file binds nothing twice. */
(function () {
	if (Object.prototype.hasOwnProperty.call(HTMLElement.prototype, 'popover')) return;
	var html = document.documentElement;
	if (html.hasAttribute('data-popover-shim')) return;
	html.setAttribute('data-popover-shim', '');

	var style = document.createElement('style');
	style.textContent =
		'[popover]{display:none;position:fixed;top:0;right:0;bottom:0;left:0;margin:auto;' +
		'height:-webkit-fit-content;height:fit-content;z-index:1000;' +
		'background:var(--background,#fff);color:inherit;box-shadow:0 0 0 100vmax rgba(0,0,0,.35)}' +
		'[popover][data-open]{display:block}';
	document.head.appendChild(style);

	function hideAll(except) {
		var open = document.querySelectorAll('[popover][data-open]');
		for (var i = 0; i < open.length; i++) if (open[i] !== except) open[i].removeAttribute('data-open');
	}

	document.addEventListener('click', function (event) {
		var button = event.target.closest && event.target.closest('[popovertarget]');
		if (!button) {
			// A click outside an open popover closes it, as the browser's own does.
			if (!(event.target.closest && event.target.closest('[popover]'))) hideAll(null);
			return;
		}
		var target = document.getElementById(button.getAttribute('popovertarget'));
		if (!target) return;
		var action = button.getAttribute('popovertargetaction') || 'toggle';
		var open = target.hasAttribute('data-open');
		if (action === 'hide' || (action === 'toggle' && open)) {
			target.removeAttribute('data-open');
		} else {
			hideAll(target);
			target.setAttribute('data-open', '');
			var first = target.querySelector('input, textarea, select, button');
			if (first) first.focus();
		}
	});

	document.addEventListener('keydown', function (event) {
		if (event.key === 'Escape' || event.keyCode === 27) hideAll(null);
	});
})();
