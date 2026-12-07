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
	var working = document.getElementById('working');
	var form = document.getElementById('say');
	var input = form.elements.text;
	var heading = document.getElementById('agent');
	var about = document.getElementById('subject');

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

	/* ---- the page ---- */

	function line(role, text) {
		var item = document.createElement('li');
		item.setAttribute('data-role', role);
		var who = document.createElement('strong');
		who.textContent = role === 'user' ? 'You' : role === 'assistant' ? (session ? session.agent.name : 'Agent') : 'Note';
		var said = document.createElement('p');
		said.textContent = text;
		item.appendChild(who);
		item.appendChild(said);
		log.appendChild(item);
		item.scrollIntoView({ block: 'end' });
		return item;
	}

	function status(text) {
		working.textContent = text || '';
	}

	function setBusy(now) {
		busy = now;
		form.elements.send.disabled = now;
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
			say(body.text || 'Tell me about ' + (body.ref || 'this') + '.');
		},
		shown: function () { visible = true; input.focus(); tell('state', { open: true, busy: busy, unread: false }); },
		hidden: function () { visible = false; }
	};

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
				var error = new Error(data.detail || 'HTTP ' + response.status);
				error.status = response.status;
				throw error;
			});
		});
	}

	function mint(reason) {
		var asked = host.tickets === 'host'
			? ask('need.ticket', { reason: reason, conversation: conversation })
			: fetch('/api/embed/v1/public/tickets', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ site: config.site, agent: config.agent, conversation: conversation })
			}).then(function (response) {
				return response.json().then(function (data) {
					return response.ok ? data : { error: data.detail || 'HTTP ' + response.status };
				});
			});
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
			if (data.agent.greeting) line('assistant', data.agent.greeting);
			status('');
			form.hidden = false;
		}).catch(function (error) {
			status('This chat cannot start: ' + error.message);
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

	function round(left, retried) {
		status('Thinking…');
		return fresh().then(function () {
			return call('/api/embed/v1/turn', { messages: messages, conversation: conversation, private: hidden });
		}).then(function (data) {
			var reply = data.message || { role: 'assistant', content: '' };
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

	function say(words) {
		words = String(words || '').trim();
		if (!words || busy || !session) return;
		line('user', words);
		var content = notes.length ? '[' + notes.join(' ') + ']\n' + words : words;
		notes = [];
		var before = messages.length;
		messages.push({ role: 'user', content: content });
		setBusy(true);
		round(MAX_ROUNDS, false).then(function (answer) {
			line('assistant', answer);
			if (session.transcript === 'host' && host.tickets === 'host') {
				tell('transcript', { conversation: conversation, turn: { at: new Date().toISOString(), user: words, assistant: answer, messages: messages.slice(before) } });
			}
		}).catch(function (error) {
			// Leave the conversation as it was before this message.
			messages.length = before;
			line('note', REFUSALS[error.status] || 'That did not work: ' + error.message);
		}).then(function () {
			status('');
			setBusy(false);
		});
	}

	form.addEventListener('submit', function (event) {
		event.preventDefault();
		var words = input.value;
		input.value = '';
		say(words);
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
