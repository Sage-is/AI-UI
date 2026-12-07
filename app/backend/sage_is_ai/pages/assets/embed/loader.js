/* Sage chat loader: the host half of the embed contract, version 1
 * (docs/contracts/embed.md). One file, no dependencies.
 *
 *   <script src="https://box.example/embed/v1/loader.js" data-site="my-site"
 *           data-agent="guide" defer></script>
 *
 * It adds a talk button and a panel that frames AI-UI's chat. It never sees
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
	var button = null;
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

	var seen = subject().marker;
	function subjectChanged() {
		var now = subject();
		if (now.marker === seen) return;
		seen = now.marker;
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
				tickets: urls.ticket ? 'host' : 'public',
				page: location.origin + location.pathname,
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
		var apply = element('button', 'Apply');
		var dismiss = element('button', 'Dismiss');
		apply.type = dismiss.type = 'button';
		function act(action) {
			return function (event) {
				// Only a real click by the person. A script-made click does nothing.
				if (!event.isTrusted || apply.disabled) return;
				apply.disabled = dismiss.disabled = true;
				status.textContent = action === 'apply' ? 'Applying…' : 'Dismissing…';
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
		if (!frame.src) frame.src = frameUrl();
		if (panel.showPopover) panel.showPopover(); else { panel.hidden = false; sync(true); }
	}

	function hide() {
		if (!shown) return;
		if (panel.hidePopover) panel.hidePopover(); else { panel.hidden = true; sync(false); }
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
		return url.href;
	}

	function build() {
		frame.title = cfg.title || 'Chat';
		frame.setAttribute('data-sage-chat-frame', '');
		frame.setAttribute('referrerpolicy', 'origin');
		frame.style.cssText = 'display:block;border:0;width:100%;flex:1 1 auto;min-height:0';
		cards.setAttribute('data-sage-chat-cards', '');
		cards.setAttribute('aria-live', 'polite');
		// Layout only: the cards scroll on their own, so the chat keeps at least half the panel.
		cards.style.cssText = 'flex:none;max-height:50%;overflow:auto';
		panel.setAttribute('data-sage-chat-panel', '');
		panel.setAttribute('aria-label', frame.title);
		panel.appendChild(cards);
		panel.appendChild(frame);

		var inline = cfg.inline && document.querySelector(cfg.inline);
		if (inline) {
			// Inline: the chat sits in the page, always shown, with no button.
			panel.style.cssText = 'display:flex;flex-direction:column;width:100%;height:100%;min-height:24rem';
			inline.appendChild(panel);
			shown = true;
			frame.src = frameUrl();
			return;
		}

		var side = cfg.position === 'left' ? 'left' : 'right';
		if ('popover' in HTMLElement.prototype) panel.popover = 'manual'; else panel.hidden = true;
		if (cfg.panelId) panel.id = cfg.panelId;
		panel.addEventListener('toggle', function (event) { sync(event.newState === 'open'); });
		// Layout only. A host styles the look through [data-sage-chat-panel] and
		// [data-sage-chat-button], and moves both with the custom properties. The
		// button sits above the page's own layers unless the host sets --sage-chat-z.
		panel.style.cssText =
			'position:fixed;inset:auto;margin:0;padding:0;flex-direction:column;' + side + ':var(--sage-chat-inset,1rem);' +
			'bottom:calc(var(--sage-chat-bottom,1rem) + 3.5rem);width:min(24rem,calc(100vw - 2rem));' +
			'height:min(36rem,calc(100dvh - var(--sage-chat-bottom,1rem) - 5rem));max-height:none;overflow:hidden;z-index:var(--sage-chat-z,2147483000)';
		var close = element('button', 'Close');
		close.type = 'button';
		close.setAttribute('data-sage-chat-close', '');
		close.addEventListener('click', hide);
		panel.insertBefore(close, cards);

		button = element('button', cfg.label || 'Chat');
		button.type = 'button';
		button.setAttribute('data-sage-chat-button', '');
		button.setAttribute('aria-expanded', 'false');
		button.style.cssText = 'position:fixed;' + side + ':var(--sage-chat-inset,1rem);bottom:var(--sage-chat-bottom,1rem);' +
			'z-index:var(--sage-chat-z,2147483000)';
		button.addEventListener('click', function () { if (shown) hide(); else show(); });

		// The popover's own display rule hides it when closed; flex applies when open.
		var style = element('style', '[data-sage-chat-panel]:popover-open,[data-sage-chat-panel]:not([popover]):not([hidden]){display:flex}');
		document.head.appendChild(style);
		document.body.appendChild(button);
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
