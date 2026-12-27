/* Copy buttons on the no-build pages (2026-12-11).
 *
 * A button marked `data-copy` copies the text of the <pre> beside it
 * (templates/_settings.html, copy_block). With a value, `data-copy="/?models=x"`,
 * it copies that address whole, as the reader's own browser knows it. One
 * listener on the document, so a button that arrives with a Startr Swap works
 * too, and a second copy of this file binds nothing twice.
 *
 * The clipboard API needs a secure page; on plain http the text is selected
 * and copied the old way; if that fails too, it stays selected and the
 * button says so. */
(function () {
	var html = document.documentElement;
	if (html.hasAttribute('data-copy-installed')) return;
	html.setAttribute('data-copy-installed', '');

	function select(el) {
		var range = document.createRange();
		range.selectNodeContents(el);
		var sel = window.getSelection();
		sel.removeAllRanges();
		sel.addRange(range);
	}

	function say(button, words) {
		if (!button.dataset.label) button.dataset.label = button.textContent;
		button.textContent = words;
		clearTimeout(button._copyTimer);
		button._copyTimer = setTimeout(function () {
			button.textContent = button.dataset.label;
		}, 1600);
	}

	function fallback(button, pre) {
		select(pre);
		var ok = false;
		try {
			ok = document.execCommand('copy');
		} catch (e) {
			ok = false;
		}
		say(button, ok ? 'Copied' : 'Selected');
	}

	// An address has no <pre> of its own, so it gets one out of sight: the rest of
	// this file then copies it the same way.
	function hold(button, link) {
		var pre = document.createElement('pre');
		pre.textContent = new URL(link, location.href).href;
		pre.style.cssText = 'position:fixed;top:0;left:-9999px';
		button.parentElement.appendChild(pre);
		setTimeout(function () {
			pre.remove();
		}, 3000);
		return pre;
	}

	document.addEventListener('click', function (event) {
		var button = event.target.closest && event.target.closest('[data-copy]');
		if (!button) return;
		var link = button.getAttribute('data-copy');
		var pre = link
			? hold(button, link)
			: button.parentElement && button.parentElement.querySelector('pre');
		if (!pre) return;
		if (navigator.clipboard && window.isSecureContext) {
			// A browser that asks for permission may never answer; after a second
			// the text is selected instead, so the person is never left guessing.
			var answered = false;
			var late = setTimeout(function () {
				if (!answered) fallback(button, pre);
			}, 1000);
			navigator.clipboard.writeText(pre.textContent).then(
				function () {
					answered = true;
					clearTimeout(late);
					say(button, 'Copied');
				},
				function () {
					answered = true;
					clearTimeout(late);
					fallback(button, pre);
				}
			);
		} else {
			fallback(button, pre);
		}
	});
})();
