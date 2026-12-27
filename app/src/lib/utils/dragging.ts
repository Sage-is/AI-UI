// What is held in the sidebar, and the place under the pointer. Every row, folder and
// list reads both here, so none can disagree and nothing is left behind.
import { get, writable } from 'svelte/store';

export type Held = {
	type: 'chat' | 'folder';
	id: string;
	title: string;
	from: string | null; // the folder it is in
};

export const held = writable<Held | null>(null);
export const over = writable<string | null>(null);

// The place under the pointer, plain in both themes, and one that could take what is held.
export const MARK =
	'--oe:2px solid var(--color-blue-500); outline-offset:-2px; --bgc:color-mix(in srgb, var(--color-blue-500) 22%, transparent); --radius:0.5rem';
export const PLACE =
	'--oe:1px dashed var(--color-gray-400); outline-offset:-1px; --radius:0.5rem';

let showing: ReturnType<typeof setTimeout> | undefined;

const putDown = () => {
	clearTimeout(showing);
	held.set(null);
	over.set(null);
};

/** Starts a drag: the browser carries a card with the title. `item` is for another window. */
export const pickUp = (event: DragEvent, what: Held, item: object | null = null) => {
	event.stopPropagation();
	const data = event.dataTransfer!;
	data.setData('text/plain', JSON.stringify({ type: what.type, id: what.id, item }));
	data.effectAllowed = 'move';

	const card = document.createElement('div');
	card.setAttribute('style', '--pos:fixed; --top:-200px; --left:0; --pt:14px; --pl:14px');
	card.innerHTML =
		'<div style="--maxw:16rem; --px:0.7rem; --py:0.4rem; --radius:0.5rem; --size:0.8rem; --ws:nowrap; --of:hidden; text-overflow:ellipsis; --bgc:var(--text-main); --c:var(--background); --b:1px solid var(--background)"></div>';
	card.firstElementChild!.textContent = what.title;
	document.body.append(card);
	data.setDragImage(card, 0, 0);

	// The browser takes its picture first. A page that moves before that ends the drag.
	clearTimeout(showing);
	showing = setTimeout(() => held.set(what));
	setTimeout(() => card.remove());
};

/** Whether the folder would change anything: not itself, one inside it, or where it is. */
export const takes = (what: Held, folderId: string, folders: Record<string, any>) => {
	if (what.from === folderId) return false;
	if (what.type === 'folder') {
		for (let at = folderId; at; at = folders[at]?.parent_id) {
			if (at === what.id) return false;
		}
	}
	return true;
};

/** For a place's dragover: takes what is held, or turns it down and lets nothing behind take it. */
export const offer = (event: DragEvent, place: string, takesIt = true) => {
	event.stopPropagation();
	if (!takesIt) return;
	event.preventDefault();
	over.set(place);
};

/** Ends every drag, however it ended. Call once; the answer takes the listeners away. */
export const watchDragging = () => {
	const leave = (event: DragEvent) => {
		if (!event.relatedTarget) over.set(null); // out of the window
	};
	const nowhere = () => over.set(null); // first of all; a place under the pointer sets it again
	// The mouse is silent during a drag: its first move ends one whose row was redrawn.
	const moved = () => {
		if (get(held) || get(over)) putDown();
	};
	const stop = new AbortController();
	const listen = (type: string, handler: any) =>
		window.addEventListener(type, handler, { capture: true, signal: stop.signal });

	listen('dragend', putDown);
	listen('drop', nowhere);
	listen('dragleave', leave);
	listen('dragover', nowhere);
	listen('mousemove', moved);
	return () => {
		stop.abort();
		putDown();
	};
};
