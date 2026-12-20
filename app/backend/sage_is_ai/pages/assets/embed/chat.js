/* Sage chat frame: the conversation and its turn loop (docs/contracts/embed.md,
 * version 1). Runs inside AI-UI's /embed/v1/chat page, framed by a host page
 * or opened on its own.
 *
 * The ticket lives in this file's memory and nowhere else. The loop runs here:
 * each round is one call to /api/embed/v1/turn, and a tool the model asks for
 * goes to the host page over one message port, in MCP's shapes.
 */
(function () {
	'use strict';

	var config = JSON.parse(document.getElementById('embed-config').textContent);
	var CAPABILITIES = { contract: 1, blocks: ['card', 'form'], transports: ['relay'], transcripts: ['host', 'aiui', 'none'] };
	var MAX_ROUNDS = 6;
	var MAX_BYTES = 64 * 1024;

	var log = document.getElementById('log');
	var form = document.getElementById('say');
	var input = form.elements.text;
	var bar = document.getElementById('bar');
	var heading = document.getElementById('agent');
	var about = document.getElementById('subject');
	var face = document.getElementById('face');
	var mark = face.getAttribute('src'); // the box's own mark, until the agent's picture is known

	// Opened on its own with no theme from a host: the visitor's light or dark.
	if (!document.documentElement.dataset.theme && window.matchMedia('(prefers-color-scheme: dark)').matches) {
		document.documentElement.dataset.theme = 'dark';
	}

	var port = null;
	var host = { capabilities: {}, tickets: 'public', framed: window.parent !== window };
	var ticket = null; // {ticket, expires_at}
	var stale = false; // the page's subject changed: mint again before the next turn
	var session = null;
	var messages = [];
	var notes = []; // what happened to cards, told to the model with the next message
	var conversation = 'c_' + Array.from(crypto.getRandomValues(new Uint8Array(12)), function (b) {
		return b.toString(16).padStart(2, '0');
	}).join('');
	var waiting = {}; // message id -> resolve
	var seq = 0;
	var busy = false;
	var visible = !host.framed;
	var mode = config.mode === 'form' ? 'form' : 'chat';
	var gated = false; // up_front: the chat waits until the form is sent
	var later = null; // an ask that came before the session
	var sent = {}; // form name -> true once sent
	var kept = []; // the words on screen, sent with a form so the chat stands in for its message
	var held = null; // a form "Contact us" asked for, drawn once the visitor has said what they need
	var pending = null; // the "Thinking…" row while a turn runs
	var introduced = null; // a website visitor's details, sent with their first message
	if (host.framed) bar.hidden = true; // until the host says it draws no header of its own

	/* ---- the page: AI-UI's chat, drawn from text ---- */

	// The look is startr.style props, set through the style object (embed/chat.css has the rest).
	function styled(node, props) {
		node.style.cssText = props;
		return node;
	}

	function element(tag, text) {
		var node = document.createElement(tag);
		if (text) node.textContent = text;
		return node;
	}

	function unseen(text) {
		var label = element('span', text);
		label.setAttribute('data-sr', '');
		return label;
	}

	function picture() {
		var img = element('img');
		img.alt = '';
		img.width = img.height = 28;
		img.src = (session && session.agent.image) || mark;
		return styled(img, '--w:1.75rem; --h:1.75rem; --radius:999px; --mt:.1rem; object-fit:cover; flex:none');
	}

	// A new row goes above the "Thinking…" row, and the log follows it down.
	function add(item, top) {
		if (pending && pending.parentNode === log && item !== pending) log.insertBefore(item, pending);
		else log.appendChild(item);
		log.scrollTop = top ? item.offsetTop - 8 : log.scrollHeight;
		return item;
	}

	var NOTE = '--as:center; --maxw:92%; --ta:center; --size:.78rem; --lh:1.45; --c:var(--text-muted)';

	function noted(item, text) {
		item.setAttribute('data-role', 'note');
		styled(item, NOTE);
		item.replaceChildren(unseen('Note: '), document.createTextNode(text));
		return item;
	}

	function line(role, text) {
		var item = element('li');
		item.setAttribute('data-role', role);
		if (role === 'user') {
			styled(item, '--as:flex-end; --maxw:85%; --p:.5rem .9rem; --radius:1.25rem; --ws:pre-wrap; overflow-wrap:anywhere; ' +
				'--bgc:color-mix(in srgb, var(--text-main) 7%, var(--background))');
			item.appendChild(unseen('You: '));
			item.appendChild(document.createTextNode(text));
		} else if (role === 'assistant') {
			styled(item, '--d:flex; --g:.6rem; --ai:flex-start');
			var body = styled(element('div'), '--minw:0; --fx:1; overflow-wrap:anywhere');
			body.appendChild(styled(element('strong', session ? session.agent.name : 'Agent'), '--d:block; --size:.8rem; --mb:.15rem'));
			var said = element('div');
			said.setAttribute('data-md', '');
			said.appendChild(markdown(text));
			body.appendChild(said);
			item.appendChild(picture());
			item.appendChild(body);
		} else {
			noted(item, text);
		}
		if (role === 'user' || role === 'assistant') kept.push({ role: role, text: String(text) });
		return add(item);
	}

	/* An answer's Markdown: paragraphs, lists, code, bold, italics and links. Built
	 * from text nodes, never parsed as HTML, so nothing in an answer runs or loads. */
	var BULLET = /^\s*([-*•+]|\d{1,3}[.)])\s+/;
	var FENCE = /^\s*```/;
	var HEADING = /^\s{0,3}#{1,6}\s+(.*)$/;

	function markdown(source) {
		var out = document.createDocumentFragment();
		var lines = String(source || '').replace(/\r\n?/g, '\n').split('\n');
		var i = 0;
		while (i < lines.length) {
			var now = lines[i];
			if (!now.trim()) { i++; continue; }
			if (FENCE.test(now)) {
				var code = [];
				for (i++; i < lines.length && !FENCE.test(lines[i]); i++) code.push(lines[i]);
				i++; // the closing fence
				out.appendChild(element('pre')).appendChild(element('code', code.join('\n')));
				continue;
			}
			var heading = HEADING.exec(now);
			if (heading) {
				inline(out.appendChild(element('p')).appendChild(element('strong')), heading[1]);
				i++;
				continue;
			}
			if (BULLET.test(now)) {
				var list = element(/^\s*\d/.test(now) ? 'ol' : 'ul');
				for (; i < lines.length && BULLET.test(lines[i]); i++) inline(list.appendChild(element('li')), lines[i].replace(BULLET, ''));
				out.appendChild(list);
				continue;
			}
			var para = [];
			for (; i < lines.length && lines[i].trim() && !BULLET.test(lines[i]) && !FENCE.test(lines[i]) && !HEADING.test(lines[i]); i++) {
				para.push(lines[i].trim());
			}
			inline(out.appendChild(element('p')), para.join('\n'));
		}
		return out;
	}

	// **bold**, `code`, [words](https://…) and *italics*. Underscores stay as typed: tool names have them.
	var INLINE = /\*\*([^*\n]+?)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|\*([^\s*][^*\n]*?)\*/g;

	// Bold and italics hold code and links too ("**`flag`**"); their own text has no asterisk, so this ends.
	function inline(parent, text) {
		var pattern = new RegExp(INLINE.source, 'g');
		var at = 0;
		var match;
		while ((match = pattern.exec(text))) {
			words(parent, text.slice(at, match.index));
			if (match[1] !== undefined) inline(parent.appendChild(element('strong')), match[1]);
			else if (match[2] !== undefined) parent.appendChild(element('code', match[2]));
			else if (match[3] !== undefined) parent.appendChild(link(match[3], match[4]));
			else inline(parent.appendChild(element('em')), match[5]);
			at = pattern.lastIndex;
		}
		words(parent, text.slice(at));
		return parent;
	}

	function words(parent, text) {
		text.split('\n').forEach(function (part, n) {
			if (n) parent.appendChild(element('br'));
			if (part) parent.appendChild(document.createTextNode(part));
		});
	}

	// A link opens in a new tab and shows where it goes.
	function link(text, href) {
		var url;
		try { url = new URL(href); } catch (error) { return document.createTextNode(text); }
		var bit = document.createDocumentFragment();
		var anchor = element('a', text);
		anchor.href = url.href;
		anchor.target = '_blank';
		anchor.rel = 'noopener noreferrer';
		bit.appendChild(anchor);
		bit.appendChild(styled(element('small', ' (' + url.host + ')'), '--c:var(--text-muted)'));
		return bit;
	}

	// What the agent is doing, as a row with its picture and three dots; empty removes it.
	function status(text) {
		if (!text) {
			if (pending) pending.remove();
			pending = null;
			return;
		}
		if (!pending) {
			pending = styled(element('li'), '--d:flex; --g:.6rem; --ai:center; --size:.82rem; --c:var(--text-muted)');
			pending.setAttribute('data-role', 'working');
			pending.setAttribute('data-cy', 'embed-working');
			var dots = element('span');
			dots.setAttribute('data-dots', '');
			dots.setAttribute('aria-hidden', 'true');
			dots.append(element('span'), element('span'), element('span'));
			pending.append(picture(), dots, element('span'));
			log.appendChild(pending);
		}
		pending.lastChild.textContent = text;
		log.scrollTop = log.scrollHeight;
	}

	// The send button wakes once there is something to send.
	function ready() {
		form.elements.send.disabled = busy || !input.value.trim();
	}

	function grow() {
		input.style.height = 'auto';
		input.style.height = Math.min(input.scrollHeight, 144) + 'px';
	}

	function setBusy(now) {
		busy = now;
		ready();
		tell('state', { open: visible, busy: now, unread: !visible && !now && messages.length > 0 });
	}

	/* A block the frame knows is drawn; any other shows as its text. */
	function block(data) {
		if (!data || typeof data !== 'object') return;
		// This frame knows cards: its own words, never the host's, which may name a record.
		if (data.type === 'card') return line('note', 'A proposed change is waiting for your tap, above the chat.');
		line('note', data.text || 'This chat cannot show "' + String(data.type) + '" yet.');
	}

	/* ---- the host page, over one port ---- */

	function tell(type, body, re) {
		if (!port) return null;
		var id = 'f' + ++seq;
		port.postMessage({ sage: 'chat', v: 1, type: type, id: id, re: re || null, body: body || {} });
		return id;
	}

	function ask(type, body) {
		return new Promise(function (resolve, reject) {
			var id = tell(type, body);
			if (!id) return reject(new Error('This chat is not connected to its page.'));
			waiting[id] = resolve;
			setTimeout(function () {
				if (waiting[id]) { delete waiting[id]; reject(new Error('The page did not answer.')); }
			}, 30000);
		});
	}

	function fromHost(event) {
		var message = event.data;
		if (!message || message.sage !== 'chat' || message.v !== 1) return;
		if (JSON.stringify(message).length > MAX_BYTES) return;
		var body = message.body || {};
		if (message.re && waiting[message.re]) {
			var resolve = waiting[message.re];
			delete waiting[message.re];
			return resolve(body);
		}
		var handler = HANDLERS[message.type];
		if (handler) handler(body);
	}

	var HANDLERS = {
		init: function (body) {
			host.capabilities = body.capabilities || {};
			host.tickets = body.tickets === 'host' ? 'host' : 'public';
			host.page = typeof body.page === 'string' ? body.page.slice(0, 500) : '';
			// What the page declares about itself; the page note is made from these.
			host.title = typeof body.title === 'string' ? body.title.slice(0, 200) : '';
			host.about = typeof body.about === 'string' ? body.about.slice(0, 500) : '';
			if (body.mode === 'form') mode = 'form';
			// A host that draws its own header says so; the chat then shows none.
			bar.hidden = body.chrome === 'panel';
			show(body.subject);
			start();
		},
		subject: function (body) {
			show(body);
			stale = true;
		},
		'block.result': function (body) {
			var words = { applied: 'Applied.', dismissed: 'Dismissed.', failed: 'Not applied.', expired: 'Expired.' };
			// The person reads the host's summary. The model hears only which card and its state:
			// the summary is the host's words about a record, and may name people.
			line('note', body.summary ? String(body.summary) : (words[body.state] || 'Changed.'));
			var state = /^[a-z]{1,16}$/.test(String(body.state)) ? body.state : 'changed';
			var card = /^[A-Za-z0-9_-]{1,64}$/.test(String(body.proposal)) ? ' ' + body.proposal : '';
			notes.push('Proposal' + card + ' is now ' + state + '.');
		},
		ask: function (body) {
			if (!session) { later = body; return; }
			asked(body);
		},
		shown: function () { visible = true; input.focus(); tell('state', { open: true, busy: busy, unread: false }); },
		hidden: function () { visible = false; }
	};

	// The question a form's message field asks ("What can we help with?"). In a chat the
	// chat opens with it, and the visitor's answer stands in for the field.
	function question(name) {
		var spec = session && session.forms ? session.forms[name] : null;
		var field = spec ? spec.fields.filter(function (f) { return f.name === 'message'; })[0] : null;
		return field ? field.label : '';
	}

	function asked(body) {
		if (body.form) {
			var name = String(body.form);
			if (introduced || sent[name]) {
				line('note', 'The team has your details. Ask your question here, and they will reply.');
				if (visible) input.focus();
				return;
			}
			if (gated) {
				var first = log.querySelector('[data-form] input');
				if (first && visible) first.focus();
				return;
			}
			var asking = mode === 'chat' ? question(name) : '';
			var answered = kept.some(function (said) { return said.role === 'user'; });
			if (asking && !answered && !sent[name]) {
				var last = kept.length ? kept[kept.length - 1] : null;
				if (!last || last.role !== 'assistant' || last.text !== asking) {
					line('assistant', asking);
					messages.push({ role: 'assistant', content: asking });
				}
				held = name;
				notes.push('The visitor pressed Contact us: they want the team to reply. Help them say what they need. The page offers them the contact form; never ask for their details in the chat.');
				input.focus();
				return;
			}
			if (!drawForm(name)) line('note', 'This chat has no form by that name.');
			return;
		}
		say(body.text || 'Tell me about ' + (body.ref || 'this') + '.');
	}

	function show(subject) {
		about.textContent = subject && subject.title ? 'About: ' + subject.title : '';
	}

	/* ---- AI-UI, with the ticket ---- */

	function call(path, body) {
		return fetch(path, {
			method: body ? 'POST' : 'GET',
			headers: Object.assign({ Authorization: 'Bearer ' + ticket.ticket }, body ? { 'Content-Type': 'application/json' } : {}),
			body: body ? JSON.stringify(body) : undefined
		}).then(function (response) {
			return response.json().catch(function () { return {}; }).then(function (data) {
				if (response.ok) return data;
				// A refusal the frame acts on comes as {code, message}; any other is its words.
				var detail = data.detail && data.detail.code ? data.detail : { message: data.detail };
				var error = new Error(detail.message || 'HTTP ' + response.status);
				error.status = response.status;
				error.code = detail.code || '';
				throw error;
			});
		});
	}

	// A public ticket. A busy network is asked to hash first (428): the answer is a
	// nonce whose SHA-256 with the challenge starts with the asked-for zero bits.
	function publicTicket(work) {
		return fetch('/api/embed/v1/public/tickets', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ site: config.site, agent: config.agent, conversation: conversation, pow: work })
		}).then(function (response) {
			return response.json().then(function (data) {
				if (response.status === 428 && !work && data.detail && data.detail.challenge) {
					status('Getting ready…');
					return solve(data.detail.challenge, data.detail.bits).then(function (nonce) {
						return publicTicket({ challenge: data.detail.challenge, nonce: nonce });
					});
				}
				return response.ok ? data : { error: (data.detail && data.detail.challenge ? 'Too busy. Try again soon.' : data.detail) || 'HTTP ' + response.status };
			});
		});
	}

	function zeroBits(bytes) {
		var bits = 0;
		for (var i = 0; i < bytes.length; i++) {
			if (bytes[i] === 0) { bits += 8; continue; }
			return bits + Math.clz32(bytes[i]) - 24;
		}
		return bits;
	}

	function solve(challenge, bits) {
		var encoder = new TextEncoder();
		var nonce = 0;
		function batch() {
			var tries = [];
			for (var i = 0; i < 256; i++, nonce++) {
				tries.push((function (n) {
					return crypto.subtle.digest('SHA-256', encoder.encode(challenge + ':' + n)).then(function (sum) {
						return zeroBits(new Uint8Array(sum)) >= bits ? String(n) : null;
					});
				})(nonce));
			}
			return Promise.all(tries).then(function (found) {
				var hit = found.filter(function (n) { return n !== null; })[0];
				return hit !== undefined ? hit : (nonce < 50000000 ? batch() : Promise.reject(new Error('No answer.')));
			});
		}
		return batch();
	}

	function mint(reason) {
		var asked = host.tickets === 'host'
			? ask('need.ticket', { reason: reason, conversation: conversation })
			: publicTicket(null);
		return asked.then(function (data) {
			if (!data.ticket) throw new Error(data.error || 'No ticket.');
			ticket = { ticket: data.ticket, expires_at: Date.parse(data.expires_at) };
			stale = false;
		});
	}

	function fresh() {
		var soon = Date.now() + 15000;
		if (ticket && !stale && ticket.expires_at > soon) return Promise.resolve();
		return mint(!ticket ? 'start' : stale ? 'subject' : 'expired');
	}

	function start() {
		if (session) return;
		status('Connecting…');
		fresh().then(function () { return call('/api/embed/v1/session'); }).then(function (data) {
			session = data;
			heading.textContent = data.agent.name;
			document.title = data.agent.name;
			if (data.agent.image) face.src = data.agent.image;
			// The host's header shows the agent's name.
			tell('state', { open: visible, busy: busy, unread: false, title: data.agent.name });
			status('');
			var first = Object.keys(data.forms || {})[0];
			if (mode === 'form') {
				// Form mode: the form alone, and no chat.
				if (!drawForm(first)) line('note', 'This site has no form yet.');
				return;
			}
			if (data.notice) line('note', data.notice);
			if (data.agent.greeting) line('assistant', data.agent.greeting);
			// Details first, for website visitors only: a signed-in person or a client's link is known.
			if (data.ask_mode === 'up_front' && first && host.tickets === 'public') {
				gated = true;
				drawForm(first, true);
			} else {
				form.hidden = false;
			}
			if (later) { asked(later); later = null; }
		}).catch(function (error) {
			status('');
			line('note', 'This chat cannot start: ' + error.message);
		});
	}

	/* ---- tools the model asks for ---- */

	function text(result) {
		return (result.content || []).map(function (part) { return part.type === 'text' ? part.text : ''; }).join('\n');
	}

	/* The values a tool result named as private, sent with every later turn so
	 * AI-UI's filter replaces them before a model reads the result. */
	var PRIVATE_MAX = 200;
	var hidden = [];

	function keep(values) {
		if (!Array.isArray(values)) return;
		values.forEach(function (value) {
			if (typeof value === 'string' && value && hidden.indexOf(value) < 0 && hidden.length < PRIVATE_MAX) hidden.push(value);
		});
	}

	function tool(use) {
		var name = use.function.name;
		var args = {};
		try { args = JSON.parse(use.function.arguments || '{}'); } catch (error) { return Promise.resolve('The arguments were not JSON.'); }
		if (name === 'show_form') {
			var wanted = String(args.name || '');
			if (sent[wanted]) return Promise.resolve('The visitor already sent the ' + wanted + ' form. Do not ask again.');
			return Promise.resolve(drawForm(wanted)
				? 'The form is on the screen. Wait for the visitor to send it. Never ask for these details in the chat.'
				: 'There is no form by that name.');
		}
		if (name === 'ui_navigate' || name === 'ui_highlight') {
			status(name === 'ui_navigate' ? 'Opening a page…' : 'Pointing at it…');
			return ask('ui.call', { name: name.slice(3), arguments: args }).then(function (done) {
				return done.ok ? 'Done.' : 'The page could not do that.';
			});
		}
		status('Using ' + name + '…');
		return ask('mcp', { message: { jsonrpc: '2.0', id: ++seq, method: 'tools/call', params: { name: name, arguments: args } } }).then(function (body) {
			var answer = body.message || {};
			if (answer.error) return 'The tool failed: ' + answer.error.message;
			var result = answer.result || {};
			keep((result._meta || {})['sage.is/private']);
			var shown = (result._meta || {})['sage.is/block'];
			if (shown) {
				block(shown);
				if (shown.type === 'card') status('Waiting for your tap');
				return (text(result) || 'Shown to the person.') + ' The person has not acted on it yet.';
			}
			return text(result) || (result.isError ? 'The tool failed.' : 'Done.');
		});
	}

	/* ---- one message from the person: at most MAX_ROUNDS model calls ---- */

	function bytes(text) {
		return new TextEncoder().encode(text).length;
	}

	/* A visitor's turn has a size limit, which the session names. The oldest exchanges (what the
	 * person said and all that answered it) are left out until the turn fits, so a long chat
	 * goes on. The newest exchange always goes. */
	function fitting() {
		var kept = messages;
		while (session.max_turn_bytes &&
			bytes(JSON.stringify({ messages: kept, conversation: conversation, private: hidden })) > session.max_turn_bytes) {
			var next = 1;
			while (next < kept.length && kept[next].role !== 'user') next++;
			if (next >= kept.length) break;
			kept = kept.slice(next);
		}
		return kept;
	}

	function round(left, retried) {
		status('Thinking…');
		return fresh().then(function () {
			return call('/api/embed/v1/turn', { messages: fitting(), conversation: conversation, private: hidden });
		}).then(function (data) {
			var reply = data.message || { role: 'assistant', content: '' };
			// What the filter caught in our words: later turns resend the answer with it.
			keep(data.private);
			messages.push(reply);
			var uses = reply.tool_calls || [];
			if (!uses.length) return reply.content || '';
			if (left <= 1) return reply.content || 'I could not finish that in one go. Ask me to carry on.';
			return uses.reduce(function (chain, use) {
				return chain.then(function () {
					return tool(use).catch(function (error) { return 'The tool failed: ' + error.message; });
				}).then(function (content) {
					messages.push({ role: 'tool', tool_call_id: use.id, content: String(content) });
				});
			}, Promise.resolve()).then(function () { return round(left - 1, false); });
		}, function (error) {
			if (error.status === 401 && !retried) {
				ticket = null;
				return round(left, true);
			}
			throw error;
		});
	}

	var REFUSALS = {
		402: 'This chat has reached its limit for today.',
		409: 'This agent needs the privacy filter, and it is off. Tell the site\'s admin.',
		413: 'That message is too long.',
		429: 'Too many messages. Wait a moment, then try again.'
	};

	/* ---- forms: the visitor's own details, sent to the site, never to the model ---- */

	function id() {
		return Array.from(crypto.getRandomValues(new Uint8Array(12)), function (b) {
			return b.toString(16).padStart(2, '0');
		}).join('');
	}

	// "Contact us": once the visitor has said what they need, the page offers the form.
	// They open it when they are ready; the chat goes on either way.
	function offer(name) {
		var spec = session && session.forms ? session.forms[name] : null;
		if (!spec || sent[name]) return;
		var item = styled(element('li'), '--pl:2.35rem');
		item.setAttribute('data-role', 'offer');
		var button = styled(element('button', 'Leave your details for a reply'), PILL);
		button.type = 'button';
		button.addEventListener('click', function () {
			item.remove();
			drawForm(name);
		});
		item.appendChild(button);
		add(item);
	}

	// Plain properties on controls: the kit's own rules for buttons and fields outrank its props.
	var PILL = 'margin:0; padding:.45rem 1rem; border:1px solid var(--border); border-radius:999px; background:var(--background); ' +
		'color:var(--text-main); font:inherit; font-size:.85rem; font-weight:600; line-height:1.3; white-space:normal; box-shadow:none';
	var SOLID = 'align-self:flex-start; margin:0; padding:.55rem 1.25rem; border:0; border-radius:999px; background:var(--text-main); ' +
		'color:var(--background); font:inherit; font-weight:600; line-height:1.3; box-shadow:none';
	var FIELD = 'display:block; width:100%; box-sizing:border-box; margin:0; padding:.55rem .75rem; border:1px solid var(--border); ' +
		'border-radius:.65rem; background:var(--background); color:var(--text-main); font:inherit; font-weight:400; box-shadow:none';

	// `first`: the details a website visitor gives before the chat. The consent shows as
	// words above "Start the chat", and the details go to the site with the first message.
	// `again`: the details that were not sent, when the form comes back after a failed send. It
	// keeps what the visitor typed and its submission id, so a sink that did get the first try drops the second.
	function drawForm(name, first, again) {
		var spec = session && session.forms ? session.forms[name] : null;
		if (!spec || sent[name]) return false;
		var values = again ? again.fields : null;
		var submission = (again && again.submission) || id(); // one per form drawn, so a retry is the same submission
		var item = element('li');
		item.setAttribute('data-role', 'form');
		var box = styled(element('form'), '--d:flex; --fd:column; --g:.8rem; --p:1rem; --radius:1rem; border:1px solid var(--border); ' +
			'--bgc:var(--background); --size:.9rem');
		box.setAttribute('data-form', name);
		box.appendChild(styled(element('h2', first ? session.up_front_title || spec.title : spec.title), '--size:1rem; --weight:700; --m:0'));
		// In a chat the visitor already said what they need, and the chat travels with the form.
		var fields = spec.fields.filter(function (field) { return mode === 'form' || field.name !== 'message'; });
		fields.forEach(function (field) {
			var input = field.type === 'textarea' ? element('textarea') : element('input');
			if (field.type === 'textarea') input.rows = 3; else input.type = field.type;
			if (field.type !== 'checkbox') input.maxLength = field.max;
			input.name = field.name;
			input.required = !!field.required;
			if (values && field.type === 'checkbox') input.checked = values[field.name] === true;
			else if (values && values[field.name]) input.value = String(values[field.name]);
			if (field.type === 'email') input.autocomplete = 'email';
			if (field.type === 'tel') input.autocomplete = 'tel';
			if (field.name === 'name') input.autocomplete = 'name';
			if (field.type === 'checkbox') styled(input, 'margin:0 .5rem 0 0');
			else styled(input, FIELD);
			var label = styled(element('label', field.label + (field.required ? ' (required)' : '')), '--d:flex; --fd:column; --g:.3rem; --weight:600; --size:.82rem');
			label.appendChild(input);
			box.appendChild(label);
		});
		// A field people never see. A robot fills it in, and its form goes nowhere.
		var trap = element('input');
		trap.name = 'website';
		trap.tabIndex = -1;
		trap.autocomplete = 'off';
		var hole = element('p');
		hole.hidden = true;
		hole.appendChild(element('label', 'Leave this empty')).appendChild(trap);
		box.appendChild(hole);
		var consent = null;
		if (first && spec.consent && spec.consent.text) {
			box.appendChild(styled(element('p', spec.consent.text), '--m:0; --size:.82rem; --lh:1.45; --c:var(--text-muted)'));
		} else if (spec.consent && spec.consent.text) {
			consent = element('input');
			consent.type = 'checkbox';
			consent.name = 'consent';
			consent.required = true;
			styled(consent, 'margin:.1rem 0 0; flex:none');
			var agree = styled(element('label'), '--d:flex; --g:.55rem; --ai:flex-start; --size:.82rem; --lh:1.45');
			agree.appendChild(consent);
			agree.appendChild(element('span', spec.consent.text));
			box.appendChild(agree);
		}
		if (/^https?:\/\//.test(spec.privacy_url || '')) {
			var notice = element('a', 'Privacy notice (' + new URL(spec.privacy_url).host + ')');
			notice.href = spec.privacy_url;
			notice.target = '_blank';
			notice.rel = 'noopener noreferrer';
			box.appendChild(styled(element('p'), '--m:0; --size:.8rem')).appendChild(notice);
		}
		if (mode !== 'form') {
			box.appendChild(styled(element('p', first ? 'The team reads this chat and replies to you.' : 'This chat is sent with your details.'),
				'--m:0; --size:.8rem; --c:var(--text-muted)'));
		}
		var button = styled(element('button', first ? 'Start the chat' : spec.submit_label || 'Send'), SOLID);
		button.type = 'submit';
		var said = styled(element('p'), '--m:0; --size:.82rem; --c:var(--text-muted)');
		said.setAttribute('role', 'status');
		box.appendChild(button);
		box.appendChild(said);
		box.addEventListener('submit', function (event) {
			event.preventDefault();
			if (button.disabled) return;
			button.disabled = true;
			said.textContent = 'Sending…';
			var given = {};
			fields.forEach(function (field) {
				var input = box.elements[field.name];
				given[field.name] = field.type === 'checkbox' ? input.checked : input.value;
			});
			if (first) {
				// Kept here until the first message, which becomes the lead's topic. The filter
				// replaces these values in every turn from now on.
				introduced = { form: name, fields: given, website: trap.value, submission: submission, consent: !!(spec.consent && spec.consent.text) };
				keep([given.name, given.email, given.phone]);
				noted(item, 'Chatting as ' + [given.name, given.email].filter(Boolean).join(', ') + '.');
				gated = false;
				form.hidden = false;
				if (visible) input.focus();
				return;
			}
			fresh().then(function () {
				return call('/api/embed/v1/forms/' + encodeURIComponent(name), {
					id: submission, fields: given, consent: consent ? consent.checked : false,
					website: trap.value, page: host.page || '', chat: mode === 'form' ? [] : kept.slice(-40)
				});
			}).then(function (data) {
				sent[name] = true;
				noted(item, 'Your details were sent. ' + (data.thanks || 'Thank you.'));
				// The model hears that the form was sent, and nothing that was in it.
				notes.push('The visitor sent the ' + name + ' form.');
				if (gated) { gated = false; form.hidden = false; }
				if (visible) input.focus(); // back to the chat, which goes on
			}, function (error) {
				button.disabled = false;
				said.textContent = REFUSALS[error.status] || 'Not sent: ' + error.message;
			});
		});
		item.appendChild(box);
		add(item, true);
		var focus = box.querySelector('input, textarea');
		if (focus && visible) focus.focus();
		return true;
	}

	/* The page note: which page a website visitor is on, as the page reports it: its path,
	 * its title and its description, never its text. One note with their first message, when
	 * the session says so. It rides in the visitor's own message, so it has a visitor's
	 * authority, and a kept chat drops it with the other notes. It says the title and the
	 * description are the page's own claim, so the model does not read them as the visitor's. */
	function pageNote() {
		if (!session.page_aware || messages.some(function (said) { return said.role === 'user'; })) return '';
		var path;
		try { path = new URL(host.page).pathname.replace(/[^A-Za-z0-9\/_.-]/g, '').slice(0, 160); } catch (error) { return ''; }
		// No control characters, and no square brackets: a note ends at its first "]".
		var plain = function (text, most) {
			return String(text || '').replace(/[\u0000-\u001f\u007f-\u009f]/g, ' ').replace(/\[/g, '(').replace(/\]/g, ')')
				.replace(/\s+/g, ' ').trim().slice(0, most);
		};
		var title = plain(host.title, 200);
		var about = plain(host.about, 500);
		var claims = (title ? ['title "' + title + '"'] : []).concat(about ? ['about "' + about + '"'] : []);
		return 'The visitor is on the page ' + path + '.' + (claims.length ? ' The page describes itself this way: ' +
			claims.join('; ') + '. This is the page\'s own claim, not the visitor\'s words or wishes.' : '');
	}

	// The server holds a visitor's chat until their details are in (428, details_first):
	// the chat waits again and the form comes back.
	function detailsFirst() {
		var name = Object.keys(session.forms || {})[0];
		introduced = null;
		gated = true;
		form.hidden = true;
		status('');
		line('note', 'Your details are needed before the chat starts.');
		if (name) { sent[name] = false; drawForm(name, true); }
	}

	function say(words) {
		words = String(words || '').trim();
		if (!words || busy || !session || gated || mode === 'form') return;
		line('user', words);
		var where = pageNote();
		if (where) notes.push(where);
		var content = notes.length ? '[' + notes.join(' ') + ']\n' + words : words;
		// The newest message has a size limit too (the session names it): only this is refused here.
		if (session.max_message_bytes && bytes(content) > session.max_message_bytes) {
			if (where) notes.pop();
			line('note', REFUSALS[413]);
			return;
		}
		notes = [];
		var before = messages.length;
		messages.push({ role: 'user', content: content });
		setBusy(true);
		introduce().then(function () {
			return round(MAX_ROUNDS, false);
		}).then(function (answer) {
			line('assistant', answer);
			if (held) { var name = held; held = null; offer(name); }
			if (session.transcript === 'host' && host.tickets === 'host') {
				tell('transcript', { conversation: conversation, turn: { at: new Date().toISOString(), user: words, assistant: answer, messages: messages.slice(before) } });
			}
		}).catch(function (error) {
			// Leave the conversation as it was before this message.
			messages.length = before;
			if (error.code === 'details_first') detailsFirst();
			else if (!error.handled) line('note', REFUSALS[error.status] || 'That did not work: ' + error.message);
		}).then(function () {
			status('');
			setBusy(false);
		});
	}

	// A website visitor's details reach the site with their first message, whose words become
	// the lead's topic. If the site refuses them, the form comes back and the chat waits.
	function introduce() {
		if (!introduced || sent[introduced.form]) return Promise.resolve();
		var intro = introduced;
		status('Sending your details…');
		return fresh().then(function () {
			return call('/api/embed/v1/forms/' + encodeURIComponent(intro.form), {
				id: intro.submission, fields: intro.fields, consent: intro.consent, consent_by: 'notice',
				website: intro.website, page: host.page || '', chat: kept.slice(-40)
			});
		}).then(function () {
			sent[intro.form] = true;
		}, function (error) {
			introduced = null;
			gated = true;
			form.hidden = true;
			status('');
			line('note', 'Your details were not sent: ' + (REFUSALS[error.status] || error.message));
			drawForm(intro.form, true, intro);
			error.handled = true;
			throw error;
		});
	}

	form.addEventListener('submit', function (event) {
		event.preventDefault();
		var words = input.value;
		input.value = '';
		grow();
		say(words);
		ready();
	});

	input.addEventListener('input', function () {
		grow();
		ready();
	});

	// Escape closes the chat; the host page hides its panel.
	document.addEventListener('keydown', function (event) {
		if (event.key === 'Escape' && host.framed) tell('close');
	});

	input.addEventListener('keydown', function (event) {
		if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
			event.preventDefault();
			form.requestSubmit();
		}
	});

	/* ---- opening the port ---- */

	if (host.framed) {
		window.addEventListener('message', function (event) {
			// The port comes once, from the page that frames us, and only from
			// an origin this site lists.
			if (event.source !== window.parent || config.origins.indexOf(event.origin) === -1) return;
			var message = event.data;
			if (!message || message.sage !== 'chat' || message.type !== 'port' || !event.ports[0]) return;
			if (port) port.close();
			port = event.ports[0];
			port.onmessage = fromHost;
			tell('ready', { contract: 1, capabilities: CAPABILITIES });
		});
		// Nothing secret in it, so any parent may hear it; only a listed one can answer.
		window.parent.postMessage({ sage: 'chat', v: 1, type: 'hello' }, '*');
	} else {
		start();
	}
})();
