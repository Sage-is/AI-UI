/* Sage chat loader: the host half of the embed contract, version 1
 * (docs/contracts/embed.md). One file, no dependencies.
 *
 *   <script src="https://box.example/embed/v1/loader.js" data-site="my-site"
 *           data-agent="guide" defer></script>
 *
 * It adds a talk button and a panel that frames AI-UI's chat, in AI-UI's look
 * on any page, light or dark as the page is. It never sees
 * the conversation. It carries messages between the frame and this page, calls
 * the page's own server with the person's own session, and draws tap cards.
 * A card is applied only by a real click on a button this file drew.
 */
(function () {
	'use strict';

	var script = document.currentScript;
	if (!script || !script.dataset.site || window.SageChat) return;

	var cfg = script.dataset;
	var aiui = (cfg.aiui || new URL(script.src, location.href).origin).replace(/\/+$/, '');
	var mode = cfg.mode === 'form' ? 'form' : 'chat';
	var urls = { ticket: cfg.ticketUrl, mcp: cfg.mcpUrl, apply: cfg.applyUrl, transcript: cfg.transcriptUrl };
	var CAPABILITIES = {
		contract: 1,
		blocks: urls.apply ? ['card'] : [],
		ui: ['navigate', 'highlight'],
		transcripts: urls.transcript ? ['host'] : []
	};
	var MAX_BYTES = 64 * 1024;

	var frame = document.createElement('iframe');
	var cards = document.createElement('div');
	var panel = document.createElement('section');
	var head = null; // the panel's header: the agent's name, what the page is about, and Close
	var button = null;
	var chrome = 'panel'; // 'inline' when the chat sits in the page; the frame then draws its own header
	var theme = 'light';
	var port = null;
	var conversation = '';
	var seq = 0;
	var shown = false;

	/* ---- the page's own server, as the person ---- */

	function post(url, body) {
		return fetch(url, {
			method: 'POST',
			credentials: 'same-origin',
			headers: { 'Content-Type': 'application/json', 'X-CSRFToken': cfg.csrf || '' },
			body: JSON.stringify(body)
		}).then(function (response) {
			if (response.status === 204) return {};
			return response.json().then(function (data) {
				if (!response.ok) throw new Error(data.detail || data.error || 'HTTP ' + response.status);
				return data;
			});
		});
	}

	/* ---- what the person is looking at ---- */

	function subject() {
		var mark = document.querySelector('[data-sage-subject]');
		return mark
			? { marker: mark.dataset.sageSubject, ref: mark.dataset.sageSubjectRef || '', title: mark.dataset.sageSubjectTitle || '' }
			: { marker: '', ref: '', title: '' };
	}

	// What the page says it is about: <meta name="sage:about">, else its description. Never its text.
	function declared() {
		var meta = document.querySelector('meta[name="sage:about"]') || document.querySelector('meta[name="description"]');
		return meta ? String(meta.content || '') : '';
	}

	var seen = subject().marker;
	function subjectChanged() {
		var now = subject();
		if (now.marker === seen) return;
		seen = now.marker;
		about(now.title);
		send('subject', { ref: now.ref, title: now.title });
	}

	/* ---- messages ---- */

	var held = []; // asks made before the frame connected, sent once it does

	function send(type, body, re) {
		if (!port) {
			if (type === 'ask') held.push(body);
			return;
		}
		port.postMessage({ sage: 'chat', v: 1, type: type, id: 'h' + ++seq, re: re || null, body: body || {} });
	}

	function fromFrame(event) {
		var message = event.data;
		if (!message || message.sage !== 'chat' || message.v !== 1) return;
		if (JSON.stringify(message).length > MAX_BYTES) return;
		var body = message.body || {};
		var handler = HANDLERS[message.type];
		if (handler) handler(body, message.id);
	}

	var HANDLERS = {
		ready: function () {
			var now = subject();
			send('init', {
				capabilities: CAPABILITIES,
				mode: mode,
				chrome: chrome,
				tickets: urls.ticket ? 'host' : 'public',
				page: location.origin + location.pathname,
				title: String(document.title || '').slice(0, 200),
				about: declared().slice(0, 500),
				subject: { ref: now.ref, title: now.title }
			});
			if (shown) send('shown');
		},
		'need.ticket': function (body, id) {
			if (!urls.ticket) return send('ticket', { error: 'This site mints no tickets.' }, id);
			conversation = body.conversation || conversation;
			post(urls.ticket, { subject: subject().marker, conversation: conversation }).then(
				function (data) { send('ticket', { ticket: data.ticket, expires_at: data.expires_at }, id); },
				function (error) { send('ticket', { error: String(error.message || error) }, id); }
			);
		},
		mcp: function (body, id) {
			var request = body.message || {};
			var fail = function (text) {
				send('mcp', { message: { jsonrpc: '2.0', id: request.id, error: { code: -32603, message: text } } }, id);
			};
			if (!urls.mcp) return fail('This site has no tools.');
			if (request.method !== 'tools/call') return fail('Only tools/call crosses the relay.');
			request.params = request.params || {};
			// The frame never holds the signed marker; this page adds it.
			request.params._meta = { 'sage.is/subject': subject().marker, 'sage.is/conversation': conversation };
			post(urls.mcp, request).then(function (answer) {
				var meta = (answer.result && answer.result._meta) || {};
				var block = meta['sage.is/block'];
				if (block && block.type === 'card') {
					draw(block);
					// The frame learns a card is waiting, never what Apply would do.
					meta['sage.is/block'] = { type: 'card', id: block.id, state: 'pending', text: block.text || block.title || '' };
				}
				send('mcp', { message: answer }, id);
			}, function (error) { fail(String(error.message || error)); });
		},
		'ui.call': function (body, id) {
			var args = body.arguments || {};
			var done = false;
			if (body.name === 'navigate') done = navigate(String(args.path || ''));
			if (body.name === 'highlight') done = highlight(String(args.ref || ''));
			send('ui.result', { ok: done }, id);
		},
		transcript: function (body) {
			// The host files the turn under the page's own marker and its own conversation id.
			if (urls.transcript) post(urls.transcript, { conversation: conversation, subject: subject().marker, turn: body.turn }).catch(function () {});
		},
		state: function (body) {
			if (typeof body.title === 'string' && body.title) {
				frame.title = body.title.slice(0, 80);
				panel.setAttribute('aria-label', frame.title);
				if (head) head.querySelector('[data-sage-chat-name]').textContent = frame.title;
			}
			if (!button) return;
			button.toggleAttribute('data-busy', !!body.busy);
			button.toggleAttribute('data-unread', !!body.unread && !shown);
		},
		close: function () { hide(); }
	};

	window.addEventListener('message', function (event) {
		// `hello` is the one message taken from the window: only from our own
		// frame, and only from AI-UI's origin. Everything after rides the port.
		if (event.source !== frame.contentWindow || event.origin !== aiui) return;
		var message = event.data;
		if (!message || message.sage !== 'chat' || message.type !== 'hello') return;
		if (port) port.close();
		var channel = new MessageChannel();
		port = channel.port1;
		port.onmessage = fromFrame;
		frame.contentWindow.postMessage({ sage: 'chat', v: 1, type: 'port' }, aiui, [channel.port2]);
		// A port holds what is posted to it until the frame listens.
		held.splice(0).forEach(function (body) { send('ask', body); });
	});

	/* ---- ui tools: this page only ---- */

	function navigate(path) {
		if (path.charAt(0) !== '/' || path.charAt(1) === '/' || path.charAt(1) === '\\') return false;
		var target = new URL(path, location.origin);
		if (target.origin !== location.origin) return false;
		// A link click, so a page that swaps its content in place keeps the chat.
		var link = document.createElement('a');
		link.href = target.pathname + target.search + target.hash;
		link.hidden = true;
		document.body.appendChild(link);
		link.click();
		link.remove();
		return true;
	}

	function highlight(ref) {
		var found = null;
		document.querySelectorAll('[data-ref]').forEach(function (node) {
			if (!found && node.dataset.ref === ref) found = node;
		});
		if (!found) return false;
		found.scrollIntoView({ block: 'center', behavior: 'smooth' });
		found.setAttribute('data-sage-highlight', '');
		setTimeout(function () { found.removeAttribute('data-sage-highlight'); }, 4000);
		return true;
	}

	/* ---- tap cards: drawn here, applied here ---- */

	function element(tag, text) {
		var node = document.createElement(tag);
		if (text) node.textContent = text;
		return node;
	}

	// The host's own word for the button: one short line of text, or nothing.
	function wordOf(value) {
		return typeof value === 'string' ? value.replace(/\s+/g, ' ').trim().slice(0, 40) : '';
	}

	function draw(block) {
		var card = element('article');
		card.setAttribute('data-sage-card', block.id);
		card.appendChild(element('strong', block.title || 'Proposed change'));
		if (block.summary) card.appendChild(element('p', block.summary));
		if (block.lines && block.lines.length) {
			var list = element('dl');
			block.lines.forEach(function (line) {
				list.appendChild(element('dt', String(line.label)));
				list.appendChild(element('dd', String(line.value)));
			});
			card.appendChild(list);
		}
		if (block.warning) {
			var warning = element('p', block.warning);
			warning.setAttribute('role', 'note');
			card.appendChild(warning);
		}
		var status = element('p');
		status.setAttribute('role', 'status');
		var word = wordOf(block.submit_label);
		var apply = element('button', word || 'Apply');
		var dismiss = element('button', 'Dismiss');
		apply.type = dismiss.type = 'button';
		apply.setAttribute('data-sage-act', 'apply');
		dismiss.setAttribute('data-sage-act', 'dismiss');
		function act(action) {
			return function (event) {
				// Only a real click by the person. A script-made click does nothing.
				if (!event.isTrusted || apply.disabled) return;
				apply.disabled = dismiss.disabled = true;
				status.textContent = action !== 'apply' ? 'Dismissing…' : word ? word + '…' : 'Applying…';
				post(urls.apply, { proposal: block.id, action: action }).then(function (data) {
					status.textContent = data.summary || data.state || 'Done.';
					card.setAttribute('data-state', data.state || '');
					// A closed card shrinks to its result line, so the chat below stays in reach.
					card.replaceChildren(status);
					send('block.result', { proposal: block.id, state: data.state, summary: data.summary || '' });
				}, function (error) {
					status.textContent = 'That did not work: ' + String(error.message || error);
					card.setAttribute('data-state', 'failed');
					send('block.result', { proposal: block.id, state: 'failed', summary: status.textContent });
				});
			};
		}
		apply.addEventListener('click', act('apply'));
		dismiss.addEventListener('click', act('dismiss'));
		card.appendChild(apply);
		card.appendChild(dismiss);
		card.appendChild(status);
		cards.appendChild(card);
		show();
	}

	/* ---- the button and the panel ---- */

	function show() {
		if (shown) return;
		if (!frame.src) {
			retheme(); // the page is painted by now
			frame.src = frameUrl();
		}
		if (panel.showPopover) panel.showPopover(); else { panel.hidden = false; sync(true); }
	}

	function hide() {
		if (!shown) return;
		var inside = panel.contains(document.activeElement);
		if (panel.hidePopover) panel.hidePopover(); else { panel.hidden = true; sync(false); }
		if (inside && button) button.focus(); // never leave focus in a closed panel
	}

	/* The panel's own toggle event is the truth: the host page may close it too,
	 * as when it keeps one corner popout open at a time. */
	function sync(open) {
		if (shown === open) return;
		shown = open;
		if (button) {
			button.setAttribute('aria-expanded', String(open));
			if (open) button.removeAttribute('data-unread');
		}
		send(open ? 'shown' : 'hidden');
		document.dispatchEvent(new CustomEvent('sage:chat', { detail: { open: open } }));
	}

	function frameUrl() {
		var url = new URL(aiui + '/embed/v1/chat');
		url.searchParams.set('site', cfg.site);
		if (cfg.agent) url.searchParams.set('agent', cfg.agent);
		url.searchParams.set('mode', mode);
		url.searchParams.set('theme', theme);
		return url.href;
	}

	/* ---- the look: AI-UI's chat on any page ----
	 * The host page's own rules may style every button and paragraph, so these
	 * rules double their selectors to outrank them. A host still restyles through
	 * --sage-chat-accent and --sage-chat-on-accent (the button), or by matching
	 * [data-sage-chat-panel] and [data-sage-chat-button] with a stronger rule. */

	// The page's light or dark: the snippet's data-theme, the page's own data-theme, else
	// what the visitor sees. A page may declare both schemes and still paint itself light.
	function pageTheme() {
		if (cfg.theme === 'light' || cfg.theme === 'dark') return cfg.theme;
		var root = document.documentElement;
		if (root.dataset.theme === 'light' || root.dataset.theme === 'dark') return root.dataset.theme;
		var painted = [document.body, root].map(function (node) { return dark(getComputedStyle(node).backgroundColor); });
		if (painted[0] !== null) return painted[0] ? 'dark' : 'light';
		if (painted[1] !== null) return painted[1] ? 'dark' : 'light';
		// No background at all: the browser's own canvas, dark only where the page allows it.
		var scheme = getComputedStyle(root).colorScheme || '';
		var canvasDark = scheme.indexOf('dark') >= 0 &&
			(scheme.indexOf('light') < 0 || window.matchMedia('(prefers-color-scheme: dark)').matches);
		return canvasDark ? 'dark' : 'light';
	}

	// A loader may run before the page's stylesheets have painted it, so it looks again.
	function retheme() {
		theme = pageTheme();
		panel.setAttribute('data-sage-theme', theme);
		if (button) button.setAttribute('data-sage-theme', theme);
	}

	// Whether a computed colour is dark; null when it is see-through.
	function dark(value) {
		value = String(value || '');
		var n = (value.match(/-?[\d.]+/g) || []).map(Number);
		if (n.length < 3) return null;
		var alpha = /^rgba|\//.test(value) ? n[n.length - 1] : 1;
		if (alpha === 0) return null;
		if (/^(ok)?l(ab|ch)\(/.test(value)) return (n[0] > 1 ? n[0] / 100 : n[0]) < 0.5;
		var scale = /^color\(/.test(value) ? 255 : 1;
		return (0.299 * n[0] + 0.587 * n[1] + 0.114 * n[2]) * scale < 128;
	}

	var P = '[data-sage-chat-panel]';
	var B = '[data-sage-chat-button]';
	var C = '[data-sage-chat-cards]';
	var ACT = '[data-sage-act][data-sage-act]';
	var CLOSE = '[data-sage-chat-close][data-sage-chat-close]';
	var FONT = '"Nunito Sans",ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif';
	var LOOK = [
		// The kit's own light and dark, so the header meets the chat with no seam.
		P + ',' + B + '{--sc-bg:hsl(0 0% 100%);--sc-fg:hsl(0 0% 15%)}',
		'[data-sage-theme="dark"]{--sc-bg:hsl(210 30% 8%);--sc-fg:hsl(0 0% 92%)}',
		P + ',' + B + '{--sc-line:color-mix(in srgb,var(--sc-fg) 14%,transparent);--sc-muted:color-mix(in srgb,var(--sc-fg) 62%,transparent)}',
		P + ':popover-open,' + P + ':not([popover]):not([hidden]){display:flex}',
		P + P + '{box-sizing:border-box;border:1px solid var(--sc-line);border-radius:1rem;background:var(--sc-bg);color:var(--sc-fg);' +
			'font-family:' + FONT + ';font-size:15px;line-height:1.5;box-shadow:0 18px 50px rgba(0,0,0,.22),0 3px 10px rgba(0,0,0,.08);' +
			'transition:opacity .16s ease,transform .16s ease,display .16s allow-discrete,overlay .16s allow-discrete}',
		P + '[data-sage-inline]' + P + '{box-shadow:none}',
		P + '[popover]:not(:popover-open){opacity:0;transform:translateY(8px)}',
		'@starting-style{' + P + '[popover]:popover-open{opacity:0;transform:translateY(8px)}}',
		'[data-sage-chat-head]{display:flex;align-items:center;gap:.5rem;flex:none;padding:.6rem .6rem .6rem 1rem;border-bottom:1px solid var(--sc-line)}',
		'[data-sage-chat-head] > div{flex:1;min-width:0}',
		'[data-sage-chat-name][data-sage-chat-name]{display:block;margin:0;font-size:.98rem;font-weight:700;line-height:1.25;color:var(--sc-fg)}',
		'[data-sage-chat-about][data-sage-chat-about]{display:block;margin:0;font-size:.76rem;color:var(--sc-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
		'[data-sage-chat-about]:empty{display:none}',
		CLOSE + '{flex:none;display:grid;place-items:center;width:2rem;height:2rem;margin:0;padding:0;border:0;border-radius:999px;' +
			'background:transparent;color:var(--sc-muted);box-shadow:none;cursor:pointer}',
		CLOSE + ':hover{background:color-mix(in srgb,var(--sc-fg) 8%,transparent);color:var(--sc-fg);box-shadow:none}',
		B + B + '{display:inline-flex;align-items:center;gap:.5rem;margin:0;padding:.7rem 1.15rem .7rem .95rem;border:0;border-radius:999px;' +
			'background:var(--sage-chat-accent,var(--sc-fg));color:var(--sage-chat-on-accent,var(--sc-bg));font-family:' + FONT + ';' +
			'font-size:.95rem;font-weight:700;line-height:1.2;white-space:nowrap;cursor:pointer;' +
			'box-shadow:0 8px 24px rgba(0,0,0,.18),0 2px 6px rgba(0,0,0,.1);transition:transform .15s ease,box-shadow .15s ease}',
		B + B + ':hover{background:var(--sage-chat-accent,var(--sc-fg));transform:translateY(-1px);box-shadow:0 12px 28px rgba(0,0,0,.22),0 3px 8px rgba(0,0,0,.12)}',
		B + '[aria-expanded="true"] [data-icon="chat"],' + B + ':not([aria-expanded="true"]) [data-icon="shut"]{display:none}',
		B + '[data-unread]::after{content:"";position:absolute;top:.15rem;right:.15rem;width:.65rem;height:.65rem;border-radius:50%;' +
			'background:hsl(348 100% 61%);border:2px solid var(--sc-bg)}',
		C + '{display:flex;flex-direction:column;gap:.5rem;padding:.6rem .75rem;border-bottom:1px solid var(--sc-line);' +
			'background:color-mix(in srgb,var(--sc-fg) 4%,var(--sc-bg))}',
		C + ':empty{display:none}',
		'[data-sage-card][data-sage-card]{margin:0;padding:.75rem .85rem;border:1px solid var(--sc-line);border-radius:.8rem;' +
			'background:var(--sc-bg);color:var(--sc-fg);font-size:.88rem;line-height:1.45}',
		'[data-sage-card] strong{display:block;margin:0 0 .2rem;font-size:.92rem}',
		'[data-sage-card] p{margin:.25rem 0}',
		'[data-sage-card] dl{display:grid;grid-template-columns:auto 1fr;gap:.15rem .75rem;margin:.45rem 0}',
		'[data-sage-card] dt{font-weight:400;color:var(--sc-muted)}',
		'[data-sage-card] dd{margin:0;overflow-wrap:anywhere}',
		'[data-sage-card] [role="note"]{padding:.4rem .6rem;border-radius:.5rem;background:color-mix(in srgb,hsl(38 92% 50%) 18%,transparent)}',
		'[data-sage-card] [role="status"]{color:var(--sc-muted);font-size:.82rem}',
		'[data-sage-card] [role="status"]:empty{display:none}',
		ACT + '{margin:.45rem .4rem 0 0;padding:.45rem 1rem;border:1px solid var(--sc-line);border-radius:999px;background:transparent;' +
			'color:var(--sc-fg);font-family:inherit;font-size:.85rem;font-weight:700;line-height:1.2;box-shadow:none;cursor:pointer}',
		'[data-sage-act="apply"]' + ACT + '{background:var(--sc-fg);border-color:var(--sc-fg);color:var(--sc-bg)}',
		ACT + ':hover{box-shadow:none;opacity:.85}',
		ACT + ':disabled{opacity:.5;cursor:default}',
		B + ':focus-visible,' + CLOSE + ':focus-visible,' + ACT + ':focus-visible{outline:2px solid var(--sc-fg);outline-offset:2px}',
		'@media (prefers-reduced-motion:reduce){' + P + P + ',' + B + B + '{transition:none}' + B + B + ':hover{transform:none}}'
	].join('\n');

	// A constructed sheet passes a page's style-src policy; an older browser gets a style element.
	function dress() {
		try {
			var sheet = new CSSStyleSheet();
			sheet.replaceSync(LOOK);
			document.adoptedStyleSheets = document.adoptedStyleSheets.concat(sheet);
		} catch (error) {
			document.head.appendChild(element('style', LOOK));
		}
	}

	function icon(paths, size) {
		var NS = 'http://www.w3.org/2000/svg';
		var svg = document.createElementNS(NS, 'svg');
		svg.setAttribute('width', size);
		svg.setAttribute('height', size);
		svg.setAttribute('viewBox', '0 0 24 24');
		svg.setAttribute('fill', 'none');
		svg.setAttribute('stroke', 'currentColor');
		svg.setAttribute('stroke-width', '2');
		svg.setAttribute('stroke-linecap', 'round');
		svg.setAttribute('stroke-linejoin', 'round');
		svg.setAttribute('aria-hidden', 'true');
		paths.forEach(function (d) {
			var path = document.createElementNS(NS, 'path');
			path.setAttribute('d', d);
			svg.appendChild(path);
		});
		return svg;
	}

	var CHAT = ['M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z'];
	var SHUT = ['M6 9l6 6 6-6'];
	var CROSS = ['M18 6L6 18', 'M6 6l12 12'];

	function about(title) {
		if (head) head.querySelector('[data-sage-chat-about]').textContent = title ? 'About: ' + title : '';
	}

	function build() {
		theme = pageTheme();
		dress();
		frame.title = cfg.title || 'Chat';
		frame.setAttribute('data-sage-chat-frame', '');
		frame.setAttribute('referrerpolicy', 'origin');
		frame.style.cssText = 'display:block;border:0;width:100%;flex:1 1 auto;min-height:0';
		cards.setAttribute('data-sage-chat-cards', '');
		cards.setAttribute('aria-live', 'polite');
		// Layout only: the cards scroll on their own, so the chat keeps at least half the panel.
		cards.style.cssText = 'flex:none;max-height:50%;overflow:auto';
		panel.setAttribute('data-sage-chat-panel', '');
		panel.setAttribute('data-sage-theme', theme);
		panel.setAttribute('aria-label', frame.title);
		panel.appendChild(cards);
		panel.appendChild(frame);

		var inline = cfg.inline && document.querySelector(cfg.inline);
		if (inline) {
			// Inline: the chat sits in the page, always shown, with no button; the frame draws its header.
			chrome = 'inline';
			panel.setAttribute('data-sage-inline', '');
			panel.style.cssText = 'display:flex;flex-direction:column;width:100%;height:100%;min-height:24rem;overflow:hidden';
			inline.appendChild(panel);
			shown = true;
			var open = function () { retheme(); frame.src = frameUrl(); };
			if (document.readyState === 'complete') open(); else window.addEventListener('load', open, { once: true });
			return;
		}

		var side = cfg.position === 'left' ? 'left' : 'right';
		if ('popover' in HTMLElement.prototype) panel.popover = 'manual'; else panel.hidden = true;
		if (cfg.panelId) panel.id = cfg.panelId;
		panel.addEventListener('toggle', function (event) { sync(event.newState === 'open'); });
		// Where the panel and button sit (LOOK above holds how they look). A host moves
		// both with the custom properties. The button sits above the page's own
		// layers unless the host sets --sage-chat-z.
		panel.style.cssText =
			'position:fixed;inset:auto;margin:0;padding:0;flex-direction:column;' + side + ':var(--sage-chat-inset,1rem);' +
			'bottom:calc(var(--sage-chat-bottom,1rem) + 3.5rem);width:min(24rem,calc(100vw - 2rem));' +
			'height:min(36rem,calc(100dvh - var(--sage-chat-bottom,1rem) - 5rem));max-height:none;overflow:hidden;z-index:var(--sage-chat-z,2147483000)';
		head = element('header');
		head.setAttribute('data-sage-chat-head', '');
		var names = element('div');
		var name = element('strong', frame.title);
		name.setAttribute('data-sage-chat-name', '');
		var topic = element('span');
		topic.setAttribute('data-sage-chat-about', '');
		names.appendChild(name);
		names.appendChild(topic);
		var close = element('button');
		close.type = 'button';
		close.setAttribute('data-sage-chat-close', '');
		close.setAttribute('aria-label', 'Close the chat');
		close.appendChild(icon(CROSS, 18));
		close.addEventListener('click', hide);
		head.appendChild(names);
		head.appendChild(close);
		panel.insertBefore(head, cards);
		panel.addEventListener('keydown', function (event) { if (event.key === 'Escape') hide(); });
		about(subject().title);

		button = element('button');
		button.type = 'button';
		button.setAttribute('data-sage-chat-button', '');
		button.setAttribute('data-sage-theme', theme);
		button.setAttribute('aria-expanded', 'false');
		var chat = icon(CHAT, 20);
		var shut = icon(SHUT, 20);
		chat.setAttribute('data-icon', 'chat');
		shut.setAttribute('data-icon', 'shut');
		button.appendChild(chat);
		button.appendChild(shut);
		button.appendChild(element('span', cfg.label || 'Chat'));
		button.style.cssText = 'position:fixed;' + side + ':var(--sage-chat-inset,1rem);bottom:var(--sage-chat-bottom,1rem);' +
			'z-index:var(--sage-chat-z,2147483000)';
		button.addEventListener('click', function () { if (shown) hide(); else show(); });

		document.body.appendChild(button);
		if (document.readyState !== 'complete') window.addEventListener('load', retheme, { once: true });
		document.body.appendChild(panel);
	}

	/* ---- the page's hooks ---- */

	document.addEventListener('click', function (event) {
		// A "Contact us" button: data-sage-form names the agent's form.
		var wanted = event.target.closest && event.target.closest('[data-sage-form]');
		if (wanted) {
			event.preventDefault();
			show();
			send('ask', { form: wanted.dataset.sageForm || 'contact' });
			return;
		}
		var ask = event.target.closest && event.target.closest('[data-sage-ask]');
		if (!ask) return;
		event.preventDefault();
		show();
		send('ask', { ref: ask.dataset.sageAsk, text: ask.dataset.sageAskText || '' });
	});

	new MutationObserver(subjectChanged).observe(document.documentElement, {
		subtree: true,
		childList: true,
		attributes: true,
		attributeFilter: ['data-sage-subject']
	});

	window.SageChat = {
		open: show,
		close: hide,
		ask: function (ref, text) { show(); send('ask', { ref: ref || '', text: text || '' }); },
		form: function (name) { show(); send('ask', { form: name || 'contact' }); }
	};

	if (document.body) build(); else document.addEventListener('DOMContentLoaded', build);
})();
