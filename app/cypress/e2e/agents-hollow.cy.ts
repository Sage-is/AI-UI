// eslint-disable-next-line @typescript-eslint/triple-slash-reference
/// <reference path="../support/index.d.ts" />

// The hollowed `/workshop/models` route: the server's Agents page inside the app.
//
// It judges the HOST. The page itself is `workshop-agents.cy.ts`'s, and what
// every hollow shares (one shell, the back button) is `home-hollow.cy.ts` and
// `hollow-navigation.cy.ts`. What is new here: the page's own stylesheet comes
// and goes with it, a file upload stays inside, and the app hears of a change.

const HOST = '[data-cy="agents-host"]';
const ID = 'cy-hollow-agent';
const row = () => cy.get(`${HOST} [data-agent-id="${ID}"]`);

const authed = (options: Partial<Cypress.RequestOptions>) =>
	cy.window().then((win) =>
		cy.request({
			...options,
			headers: { Authorization: `Bearer ${win.localStorage.getItem('token')}` }
		} as Cypress.RequestOptions)
	);

const remove = () =>
	authed({
		method: 'DELETE',
		url: `/api/v1/models/model/delete?id=${ID}`,
		failOnStatusCode: false
	});

const agent = {
	id: ID,
	name: 'Cypress Hollow',
	base_model_id: 'cy-base-model',
	meta: { description: 'hosted' },
	params: {},
	is_active: true
};

const inTheApp = () => {
	cy.location('pathname').should('eq', '/workshop/models');
	cy.get('#workshop-container').should('exist');
	cy.get('a[href="/workshop/knowledge"]').should('exist');
};

describe('the hollowed /workshop/models hosts the Agents page', () => {
	beforeEach(() => {
		cy.loginAdmin();
		cy.visit('/');
		remove();
		authed({ method: 'POST', url: '/api/v1/models/create', body: agent });
		// Searched for, so the fixture is on the first page however many there are.
		cy.visit('/workshop/models?q=cy-hollow');
		cy.get(`${HOST} [data-cy="agents-list"]`, { timeout: 30000 }).should('exist');
	});

	afterEach(() => {
		remove();
	});

	it('keeps the address, the Workshop tabs and one shell', () => {
		inTheApp();
		cy.get(`${HOST} [data-cy="page-heading"]`).should('exist');
		cy.get(`${HOST} main, ${HOST} #toasts`).should('not.exist');
		cy.get('[data-cy="agents-failed"]').should('not.exist');
	});

	it('keeps search and views in the app, and back returns', () => {
		cy.get(`${HOST} [data-cy="agents-search"]`).clear().type('Cypress Hollow{enter}');
		cy.location('search').should('contain', 'q=Cypress');
		cy.get(`${HOST} [data-cy="agents-view"][data-view="archived"]`).click();
		cy.location('search').should('contain', 'view=archived');
		row().should('not.exist');
		inTheApp();

		cy.go('back');
		row().should('exist');
		inTheApp();
	});

	it('archives and brings back without leaving the app', () => {
		row().find('[data-cy="agents-menu-hide"]').click();
		cy.get(`${HOST} [data-cy="agents-undo"] button`).click();
		row().should('exist');
		inTheApp();
	});

	it('opens a folder and changes one without leaving the app', () => {
		row().find('[data-cy="agents-menu"]').click();
		row().find('[data-cy="agents-menu-label"] button').click();
		cy.get('dialog:modal [data-cy="agents-ask-to"]').type('cy-hollow/deep{enter}');
		cy.get(`${HOST} [data-cy="agents-folder"][data-folder="cy-hollow/deep"]`).click();
		cy.location('search').should('contain', 'tag=cy-hollow');
		row().should('exist');
		inTheApp();

		cy.get(`${HOST} [data-cy="agents-folder-rename"]`).click();
		cy.get('dialog:modal [data-cy="agents-ask-to"]').clear().type('cy-renamed{enter}');
		cy.get(`${HOST} [data-cy="agents-folder"][data-folder="cy-renamed"]`).should('exist');
		cy.location('search').should('contain', 'tag=cy-renamed');
		inTheApp();
		cy.get(`${HOST} [data-cy="agents-folder-delete"]`).click();
		cy.get('dialog:modal [data-cy="agents-ask-cancel"]').click();
		cy.get('dialog[open]').should('not.exist');
		cy.get(`${HOST} [data-cy="agents-folder-delete"]`).should('have.focus');
		row().should('exist');

		// Back skips the folder's old name, and a reload shows the new one.
		cy.go('back');
		cy.location('search').should('not.contain', 'tag=');
		cy.go('forward');
		cy.location('search').should('contain', 'tag=cy-renamed');
		cy.reload();
		cy.get(`${HOST} [data-cy="agents-folder-head"]`, { timeout: 30000 }).should('contain', 'cy-renamed');
		row().should('exist');
		inTheApp();
	});

	it("a star reaches the app's own settings, so its next save keeps it", () => {
		cy.intercept('GET', '**/api/v1/users/user/settings').as('settings');
		row().find('[data-cy="agents-star"] button').click();
		cy.wait('@settings').its('response.body.ui.pinnedModels').should('include', ID);
		row().find('[data-cy="agents-star"] button').should('have.attr', 'aria-pressed', 'true').click();
		cy.wait('@settings').its('response.body.ui.pinnedModels').should('not.include', ID);
	});

	it('a star reaches a second open tab, and one from there arrives here', () => {
		// The app saves its settings whole, so a tab that missed a star undid it.
		// This channel stands in for the other tab. The sidebar names only agents the box
		// can run, and a fresh box has no provider, so the list is given here.
		cy.intercept('GET', '**/api/models*', {
			data: [{ id: ID, name: 'Cypress Hollow', object: 'model', info: { meta: {} } }]
		});
		cy.window().then((win) => {
			const other = new BroadcastChannel('user-settings');
			const heard: string[][] = [];
			other.onmessage = (e) => heard.push(e.data.pinnedModels);
			row().find('[data-cy="agents-star"] button').click();
			cy.wrap(heard).should((h) => expect(h.at(-1)).to.include(ID));
			cy.get('#sidebar').should('contain', 'Cypress Hollow');
			cy.then(() => other.postMessage({ version: win.localStorage.version, pinnedModels: [] }));
			cy.get('#sidebar').should('not.contain', 'Cypress Hollow');
			cy.then(() => other.close());
		});
	});

	it('a link shows the new place from its top', () => {
		// From the end of a list the new one was on screen above, out of sight.
		cy.viewport(1100, 320);
		cy.get('#workshop-container').should(([box]) => {
			box.scrollTop = box.scrollHeight; // again until the resized page is laid out
			expect(box.scrollTop).to.be.gt(100);
		});
		cy.get(`${HOST} [data-cy="agents-view"][data-view="archived"]`).click();
		cy.location('search').should('contain', 'view=archived');
		cy.get('#workshop-container').invoke('scrollTop').should('be.lt', 30);
	});

	it('imports a file without leaving the app', () => {
		cy.get(`${HOST} input[type="file"]`).selectFile({
			contents: Cypress.Buffer.from(JSON.stringify([{ ...agent, name: 'Cypress Imported' }])),
			fileName: 'agents.json'
		});
		cy.get(`${HOST} [data-cy="agents-import"]`).click();
		cy.get(`${HOST} [data-cy="agents-message"]`).should('contain', 'Imported');
		authed({ url: `/api/v1/models/model?id=${ID}` })
			.its('body.name')
			.should('eq', 'Cypress Imported');
		inTheApp();
	});

	it('takes its stylesheet away when the reader leaves', () => {
		cy.get('head link[href*="/pages.css"]').should('exist');
		cy.get('a[href="/workshop/knowledge"]').click();
		cy.location('pathname').should('eq', '/workshop/knowledge');
		cy.get('head link[href*="/pages.css"]').should('not.exist');
	});
});
