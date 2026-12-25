// Host a server-rendered `/pages/*` route inside a SvelteKit route.
//
// This is the mechanism behind HOLLOWING: a Svelte route keeps its address and
// the app chrome around it, gives up its own content, and renders the
// server-rendered page instead. See
// `docs/decisions/2026-08-08-hollowing-a-svelte-route.md`.
//
// `SetupDialog.svelte` has done this since the wizard cut over, showing a setup
// panel inside a `<dialog>`. Two callers is the point where a shared copy stops
// being premature — the same rule the swap prototype was held to. SetupDialog
// is NOT rewired onto this yet: it is guarded, load-bearing and working, so it
// adopts this when something else touches it rather than as drive-by surgery.
//
// THREE THINGS THIS GETS RIGHT, each because the obvious version is broken:
//
// 1. It extracts `<main>`, never the body. A `/pages/*` response is a whole
//    document — doctype, head, its own stylesheet links, `#toasts`. Injecting
//    the body grafts a second copy of the shell inside the first.
// 2. It snapshots `childNodes` before they are moved. The collection is LIVE,
//    so moving out of it while iterating skips every second node. This one is
//    silent: you get half a page and no error.
// 3. It sends the cookie. Server-rendered pages authenticate by cookie, because
//    they cannot read the localStorage token the SPA uses. `same-origin` is
//    what carries it.

import { pushState, replaceState } from '$app/navigation';
import { page } from '$app/stores';

/** What a host needs to know after asking for a page. */
export type HostedPage =
	| { ok: true; nodes: Node[]; scripts: string[]; styles: string[] }
	| { ok: false; reason: string; offSurface?: true };

const PAGES = '/pages/';

/** Every `src` already added to this document, so a second host does not refetch. */
const loaded = new Set<string>();

/**
 * Run the scripts a hosted page declared.
 *
 * A `<script>` that arrives through `DOMParser` NEVER executes — the spec says
 * so, and there is no error. The page renders, the script sits in the DOM inert,
 * and the enhancement it carried silently does not happen. Re-creating the
 * element is the only way to run it.
 *
 * `/pages/home` is the live example: it ships `home-greeting.js`, which corrects
 * the greeting to the reader's clock. Without this the hosted page would show
 * the server's guess forever and nothing would look broken.
 */
export function adoptScripts(srcs: string[]): void {
	for (const src of srcs) {
		if (loaded.has(src)) continue;
		loaded.add(src);
		const el = document.createElement('script');
		el.src = src;
		el.defer = true;
		document.head.appendChild(el);
	}
}

/**
 * Fetch a server-rendered page and return its `<main>` children.
 *
 * Returns a result rather than throwing, and rather than returning an empty
 * list on failure. A host that cannot tell "empty page" from "fetch failed"
 * renders an empty box either way, and an empty box is the failure mode nobody
 * reports — the same silent-degradation shape as a menu losing its positioning
 * when the CDN is blocked.
 */
export async function hostPage(url: string, init?: RequestInit): Promise<HostedPage> {
	let res: Response;
	try {
		res = await fetch(url, { credentials: 'same-origin', ...init });
	} catch (err) {
		return { ok: false, reason: `${err}` };
	}

	// Landing outside `/pages/` means the server redirected us elsewhere — a
	// signed-out reader is sent to sign in. That is not an error to render, it
	// is an instruction to follow, so it is reported separately.
	if (!new URL(res.url, location.href).pathname.startsWith(PAGES)) {
		return { ok: false, reason: 'off-surface', offSurface: true };
	}
	if (!res.ok) return { ok: false, reason: `${res.status} ${res.statusText}` };

	const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
	const main = doc.querySelector('main');
	if (!main) return { ok: false, reason: 'no <main> in the response' };

	// Snapshot before the caller moves them. See note 2 above.
	return {
		ok: true,
		nodes: Array.from(main.childNodes),
		scripts: Array.from(
			doc.querySelectorAll('script[src]'),
			(s) => s.getAttribute('src') ?? ''
		).filter(Boolean),
		// The page's own sheet. The framework's is on `/static/` and the app has it.
		styles: Array.from(
			doc.querySelectorAll(`link[rel="stylesheet"][href^="${PAGES}"]`),
			(l) => l.getAttribute('href') ?? ''
		)
	};
}

/** What a hollow needs to tell this module, and how it hears back. */
export type HollowOptions = {
	/** The server page to host, e.g. `/pages/calendar`. */
	page: string;
	/** The SPA address this route answers at, e.g. `/calendar`. */
	base: string;
	/** The reader's language, for an address that names none. */
	lang?: string;
	/**
	 * Wear the page's own stylesheet for as long as it is hosted. A page that
	 * uses `pages.css`'s classes (`.btn`, a toast) needs it; one written in props
	 * alone does not. The sheet leaves with the page, so it never restyles the
	 * rest of the app.
	 */
	styled?: boolean;
	/** Called after a form in the page changed something on the server. */
	onaction?: () => void;
	/** Called whenever the hollow starts or stops waiting. */
	onloading?: (loading: boolean) => void;
	/** Called with a reason when the page could not be hosted; `''` clears it. */
	onfailed?: (reason: string) => void;
};

/**
 * Host a server page inside a Svelte route, and keep it hosted.
 *
 * Used as an action, so a hollow is one attribute rather than a block of
 * lifecycle code repeated per route:
 *
 *   <div use:hollow={{ page: '/pages/calendar', base: '/calendar' }}></div>
 *
 * TWO JOBS, and the second is why this exists rather than a bare `onMount`.
 *
 * 1. `data-swap` marks the element a Startr Swap region, scoped to THIS page's
 *    own subtree. So `?month=` swaps in place and keeps the app chrome, while a
 *    link to another surface stays a real navigation — the SPA router's job,
 *    not ours. Before this, every in-page link walked the reader out to the
 *    bare server page and the sidebar vanished.
 *
 * 2. It takes the address bar off the library. Startr Swap would push the URL
 *    it fetched, `/pages/calendar?month=…`, and a raw `history.pushState` the
 *    SvelteKit router did not create desynchronises its history bookkeeping —
 *    a back button that silently stops working. Cancelling `swap:navigate` and
 *    calling SvelteKit's own shallow `pushState` keeps the router honest and
 *    shows the address people can share: `/calendar?month=…`.
 *
 * Back and forward then arrive as a `page` store update rather than a
 * `popstate`, which is also what re-hosts. That closes a bug the `onMount`
 * version had: `loaded` below is permanent for the document, so a second visit
 * re-injected the markup but skipped `adoptScripts`, and `home-greeting.js` —
 * an IIFE — never ran again. The greeting stayed at the server's guess and
 * nothing looked broken.
 */
export function hollow(node: HTMLElement, opts: HollowOptions) {
	let current = '';
	let dead = false;

	node.setAttribute('data-swap', opts.page);

	let sheets: HTMLLinkElement[] = [];
	const wear = (hrefs: string[]) => {
		if (!opts.styled || sheets.length) return;
		// Waited for, or the page would show undressed first. A sheet that fails
		// must not keep the page away, so an error counts as an answer.
		return Promise.all(
			hrefs.map((href) => {
				const sheet = document.createElement('link');
				sheet.rel = 'stylesheet';
				sheet.href = href;
				sheets.push(sheet);
				return new Promise((done) => {
					sheet.onload = sheet.onerror = done;
					document.head.appendChild(sheet);
				});
			})
		);
	};

	const load = async (search: string) => {
		const params = new URLSearchParams(search);
		if (opts.lang && !params.has('lang')) {
			params.set('lang', opts.lang);
			search = `?${params}`;
		}
		const url = opts.page + search;
		if (url === current) return; // our own swap, arriving back through the store
		current = url;
		await show(url);
	};

	const show = async (url: string, init?: RequestInit) => {
		opts.onloading?.(true);
		const result = await hostPage(url, init);
		if (dead) return;
		if (result.ok) await wear(result.styles);
		if (dead) return;
		opts.onloading?.(false);

		if (!result.ok) {
			// An off-surface redirect means the server sent us to sign in. The SPA
			// has its own guard for that, so saying nothing is right — a reader
			// mid-redirect should not be shown an error about it.
			if (!result.offSurface) opts.onfailed?.(result.reason);
			return;
		}
		opts.onfailed?.('');

		// `replaceChildren` rather than `innerHTML`: these are parsed nodes from a
		// document we fetched, and re-serialising them through a string would be a
		// second parse for nothing.
		node.replaceChildren(...result.nodes);
		// AFTER the markup lands, because a parsed <script> never runs and the
		// re-created one expects the elements it enhances to be present.
		adoptScripts(result.scripts);
	};

	const onNavigate = (e: Event) => {
		const next = new URL((e as CustomEvent<{ url: string }>).detail.url, location.href);
		e.preventDefault();
		// Claim it BEFORE pushing, so the store update this causes is recognised
		// as our own and does not refetch what is already on screen.
		current = opts.page + next.search;
		pushState(opts.base + next.search + next.hash, {});
	};

	// A form took the reader elsewhere (`place.js`): the same claim, replacing the
	// entry, so Back does not open a folder that is gone.
	const onAddress = (e: Event) => {
		const next = new URL((e as CustomEvent<{ url: string }>).detail.url);
		e.preventDefault();
		current = opts.page + next.search;
		replaceState(opts.base + next.search, {});
	};

	// Two kinds of form never reach Startr Swap in here, and both would carry the
	// reader out to the bare page. SvelteKit takes every GET form before the event
	// gets to the document, so a search becomes an address of ours, and the store
	// loads it. Startr Swap leaves a file upload alone, so it is posted here and
	// the answer shown.
	const onSubmit = async (e: SubmitEvent) => {
		const form = e.target as HTMLFormElement;
		const url = new URL(form.action, location.href);
		const search = form.method === 'get' && url.pathname === opts.page;
		const upload =
			form.enctype === 'multipart/form-data' && url.pathname.startsWith(opts.page);
		if (!search && !upload) return;
		e.preventDefault();
		const data = new FormData(form, e.submitter);
		if (search) {
			e.stopPropagation();
			current = ''; // the same search again, after an import, is still asked for
			pushState(`${opts.base}?${new URLSearchParams(data as unknown as Record<string, string>)}`, {});
			return;
		}
		await show(url.href, { method: 'POST', body: data });
		opts.onaction?.();
	};

	// A swap that answered from the page's own address only read it. Any other
	// address is an action's.
	const onSwapped = (e: Event) => {
		const { url } = (e as CustomEvent<{ url: string }>).detail;
		if (new URL(url, location.href).pathname !== opts.page) opts.onaction?.();
	};

	node.addEventListener('swap:navigate', onNavigate);
	node.addEventListener('swap:after', onSwapped);
	node.addEventListener('page:address', onAddress);
	node.addEventListener('submit', onSubmit);

	// THE STORE IS A SIGNAL, NOT THE ANSWER. Read the real address from
	// `location`, never from `$page.url`.
	//
	// A shallow `pushState` does not update `$page.url` the way an ordinary
	// navigation does, so the subscription fires carrying the address from BEFORE
	// the push. Trusting it meant every swap was chased by a fetch of the
	// un-parameterised page, which then replaced what had just been swapped in:
	// click Next twice on the calendar and the second click landed you back on
	// the current month. A single click hid it completely — the clobber arrives
	// after the new content, so anything looking straight after the click sees
	// the right answer.
	//
	// `location` cannot drift, because it IS what the push wrote.
	//
	// The address check also stops a fetch being started by the navigation that
	// LEAVES this route, which would land in a node already on its way out.
	// `trailingSlash` is 'ignore', so both spellings count as the same place.
	const here = (path: string) => path.replace(/\/$/, '') === opts.base.replace(/\/$/, '');
	const stop = page.subscribe(() => {
		if (here(location.pathname)) void load(location.search);
	});

	return {
		destroy() {
			dead = true;
			stop();
			node.removeEventListener('swap:navigate', onNavigate);
			node.removeEventListener('swap:after', onSwapped);
			node.removeEventListener('page:address', onAddress);
			node.removeEventListener('submit', onSubmit);
			sheets.forEach((sheet) => sheet.remove());
		}
	};
}

/**
 * The custom properties a `/pages/*` fragment expects and the SPA does not
 * define.
 *
 * Both live in `pages.css:35-36` and nowhere else. Set them on the host element
 * rather than adopting the whole stylesheet, which carries rules for `.btn`,
 * `dialog` and the page shell and would restyle the app around the hole.
 *
 * Keep this in step with `pages.css`. It is two lines of duplication, chosen
 * over a blast radius.
 */
export const PAGES_VARS =
	'--line: color-mix(in srgb, currentColor 18%, transparent);' +
	'--muted: color-mix(in srgb, currentColor 65%, transparent);';
