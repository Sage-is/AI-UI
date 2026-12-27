// eslint-disable-next-line @typescript-eslint/triple-slash-reference
/// <reference path="../support/index.d.ts" />

// Chats and folders in the sidebar: a filed chat keeps its place in the dated
// list, a drag shows what is held and where it lands and leaves nothing behind,
// and deleting a folder asks about its chats.
//
// The drags are the browser's own events, sent by hand: Cypress has no real
// drag, and the card that follows the pointer is drawn by the system.

const NAMES = { chat: 'Sidebar spec chat', a: 'Sidebar spec A', b: 'Sidebar spec B' };

const api = (method: string, path: string, body?: object) =>
	cy.window({ log: false }).then((win) =>
		cy
			.request({
				method,
				url: `/api/v1${path}`,
				headers: { Authorization: `Bearer ${win.localStorage.getItem('token')}` },
				body
			})
			.its('body')
	);

const tidy = () => {
	api('GET', '/folders/').then((folders) =>
		folders
			.filter((f: { name: string }) => f.name.startsWith('Sidebar spec'))
			.forEach((f: { id: string }) => api('DELETE', `/folders/${f.id}?chats=delete`))
	);
	api('GET', '/chats/').then((chats) =>
		chats
			.filter((c: { title: string }) => c.title === NAMES.chat)
			.forEach((c: { id: string }) => api('DELETE', `/chats/${c.id}`))
	);
};

const folder = (name: string) => cy.contains('#sidebar [draggable="true"]', name);
const rows = () => cy.get('#sidebar a[href^="/c/"]').filter(`:contains("${NAMES.chat}")`);
const nothingHeld = () => {
	cy.get('#sidebar [data-drop]').should('not.exist');
	rows().parent().should('have.css', 'opacity', '1');
};

describe('chats and folders in the sidebar', () => {
	let data: DataTransfer;

	const pickUp = () => {
		data = new DataTransfer();
		// The dated list is below the folders, so its row is the last one.
		rows().last().trigger('mouseenter');
		rows().last().parent().should('have.attr', 'draggable', 'true');
		rows().last().trigger('dragstart', { dataTransfer: data });
	};

	beforeEach(() => {
		cy.loginAdmin();
		cy.visit('/');
		tidy();
		api('POST', '/folders/', { name: NAMES.a });
		api('POST', '/folders/', { name: NAMES.b });
		api('POST', '/chats/new', {
			chat: { title: NAMES.chat, history: { messages: {}, currentId: null } }
		});
		// A new browser starts with the sidebar closed.
		cy.visit('/', { onBeforeLoad: (win) => win.localStorage.setItem('sidebar', 'true') });
		rows().should('have.length', 1);
	});
	afterEach(tidy);

	it('a drag shows the places, marks the one under the pointer, and files the chat', () => {
		pickUp();
		rows().parent().should('have.css', 'opacity', '0.4');
		folder(NAMES.a).should('have.attr', 'data-drop', 'place');
		cy.get('[data-cy="take-out"]').should('not.exist'); // it is in no folder

		folder(NAMES.a).trigger('dragover', { dataTransfer: data });
		folder(NAMES.a).should('have.attr', 'data-drop', 'over');
		folder(NAMES.b).trigger('dragover', { dataTransfer: data });
		folder(NAMES.b).should('have.attr', 'data-drop', 'over');
		folder(NAMES.a).should('have.attr', 'data-drop', 'place');

		folder(NAMES.b).trigger('drop', { dataTransfer: data });
		rows().last().trigger('dragend', { dataTransfer: data });
		nothingHeld();
		rows().should('have.length', 2); // in the open folder, and still in the dated list
		cy.get('[data-cy="chat-folder-name"]').should('contain.text', NAMES.b);

		// Its own folder does not take it. The list does, and says so.
		pickUp();
		folder(NAMES.b).should('not.have.attr', 'data-drop');
		cy.get('[data-cy="take-out"]').trigger('dragover', { dataTransfer: data });
		cy.get('[data-cy="take-out"]').should('have.attr', 'data-drop', 'over');
		cy.get('[data-cy="take-out"]').trigger('drop', { dataTransfer: data });
		cy.get('body').trigger('dragend', { dataTransfer: data });
		nothingHeld();
		rows().should('have.length', 1);
	});

	it('a drag that is given up leaves nothing behind', () => {
		pickUp();
		folder(NAMES.a).trigger('dragover', { dataTransfer: data });
		folder(NAMES.a).should('have.attr', 'data-drop', 'over');
		rows().last().trigger('dragend', { dataTransfer: data });
		nothingHeld();

		// When its row is gone, nobody says the drag ended. The mouse's next move does.
		pickUp();
		folder(NAMES.a).should('have.attr', 'data-drop', 'place');
		cy.get('body').trigger('mousemove');
		nothingHeld();
		rows().should('have.length', 1);
	});

	it('hidden folders show while something is held', () => {
		cy.get('#sidebar button use[href$="#folder"]').parents('button').first().click();
		cy.contains('#sidebar', NAMES.a).should('not.exist');
		pickUp();
		folder(NAMES.a).should('have.attr', 'data-drop', 'place');
		rows().last().trigger('dragend', { dataTransfer: data });
		cy.contains('#sidebar', NAMES.a).should('not.exist');
		cy.get('#sidebar button use[href$="#folder"]').parents('button').first().click();
	});

	it('without the right to delete chats, the box offers only to delete the folder', () => {
		cy.intercept('GET', '/api/v1/folders/*/contents', {
			chats: 2,
			archived_chats: 0,
			folders: 0,
			can_delete_chats: false
		});
		folder(NAMES.a).find('button').first().trigger('mouseenter');
		folder(NAMES.a).find('button button button').last().click();
		cy.contains('[role="menuitem"]', 'Delete').click();
		cy.get('[data-cy="folder-delete-inside"]').should('contain.text', 'Chats inside: 2');
		cy.get('[data-cy="folder-delete-keep"]').should('be.focused');
		cy.get('[data-cy="folder-delete-both"]').should('not.exist');
		cy.get('[data-cy="folder-delete-cancel"]').click();
		cy.get('[data-cy="folder-delete-inside"]').should('not.exist');
		folder(NAMES.a).should('exist');
	});
});
