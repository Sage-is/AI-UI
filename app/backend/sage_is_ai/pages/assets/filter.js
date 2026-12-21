/* Filter boxes on the no-build pages (2026-12-21).
 *
 * An input with `data-filter="ID"` hides the rows of the element with that id
 * (its children marked `data-filter-row`) whose text does not hold what was
 * typed. A row with a checked box always stays, so a choice never vanishes from
 * view. The element named by `data-filter-empty` shows when nothing matches.
 *
 * Without a script the input is hidden (it carries `hidden`, lifted here) and
 * every row shows. ES5, one listener on the document, so a list that arrives
 * with a Startr Swap works too, and a second copy of this file binds nothing
 * twice. */
(function () {
	var html = document.documentElement;
	if (html.hasAttribute('data-filter-installed')) return;
	html.setAttribute('data-filter-installed', '');

	function reveal() {
		var boxes = document.querySelectorAll('input[data-filter][hidden]');
		for (var i = 0; i < boxes.length; i++) boxes[i].removeAttribute('hidden');
	}
	reveal();
	document.addEventListener('DOMContentLoaded', reveal); // loaded early, before the box exists
	document.addEventListener('swap:after', reveal);
	document.addEventListener('toggle', reveal, true); // a dialog opened by popover

	document.addEventListener('input', function (event) {
		var box = event.target;
		if (!box.hasAttribute || !box.hasAttribute('data-filter')) return;
		var list = document.getElementById(box.getAttribute('data-filter'));
		if (!list) return;
		var words = box.value.toLowerCase().trim();
		var rows = list.querySelectorAll('[data-filter-row]');
		var shown = 0;
		for (var i = 0; i < rows.length; i++) {
			var row = rows[i];
			var ticked = row.querySelector('input:checked');
			var match = !words || ticked || row.textContent.toLowerCase().indexOf(words) !== -1;
			row.hidden = !match;
			if (match) shown++;
		}
		var empty = document.getElementById(box.getAttribute('data-filter-empty') || '');
		if (empty) empty.hidden = shown > 0;
	});
})();
