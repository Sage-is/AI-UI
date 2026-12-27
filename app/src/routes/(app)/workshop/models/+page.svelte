<script lang="ts">
	// HOLLOWED, 2026-12-25. This route keeps its address, the sidebar and the
	// Workshop tabs, and hosts the server-rendered `/pages/workshop/agents`
	// instead of its own list. One Agents list, at the address people open.
	//
	// It could not simply redirect: the tabs in `workshop/+layout.svelte` are the
	// only way to Knowledge and Prompts, and the bare page has neither them nor
	// the sidebar. It comes down when the sidebar no longer needs the SPA, as
	// `home/+page.svelte` does. The mode is described in
	// `docs/no-build-surface-convention.md`, "Two modes: replace, or hollow".
	import { getContext } from 'svelte';
	import { hollow, PAGES_VARS } from '$lib/utils/pageHost';
	import { loadModels } from '$lib/apis';
	import { getUserSettings } from '$lib/apis/users';
	import { models, settings, WEBUI_NAME } from '$lib/stores';

	const i18n = getContext('i18n');

	let failed = '';
	let loading = true;

	// The app holds its own copy of both, and saves its settings whole. Without
	// this, a star pressed here would be undone by the next setting saved, and an
	// archived agent would stay in the chat's picker until a reload.
	const refresh = async () => {
		const [mine, list] = await Promise.all([
			getUserSettings('').catch(() => null),
			loadModels().catch(() => null)
		]);
		if (mine?.ui) {
			settings.set(mine.ui);
			const tabs = new BroadcastChannel('user-settings'); // the other tabs' copies too
			tabs.postMessage(mine.ui);
			tabs.close();
		}
		if (list) models.set(list);
	};
</script>

<svelte:head>
	<title>{$i18n.t('Agents')} • {$WEBUI_NAME}</title>
</svelte:head>

<!-- The kit's own background, reaching a little past the edge: in dark mode the
     app's shell stays white (its `--dark-*` props do nothing yet), and the page's
     light text would vanish on it. In light mode it is white on white. -->
<div
	data-cy="agents-host"
	use:hollow={{
		page: '/pages/workshop/agents',
		base: '/workshop/models',
		lang: $i18n.language,
		styled: true,
		onaction: refresh,
		onloading: (v) => (loading = v),
		onfailed: (v) => (failed = v)
	}}
	style="{PAGES_VARS} --toast-top:3.5rem; --py:0.8rem; --bgc:var(--background); --boxs:0 0 0 1rem var(--background)"
></div>

{#if loading}
	<p data-cy="agents-loading" style="--c:var(--color-gray-400); --size:0.8125rem">
		{$i18n.t('Loading…')}
	</p>
{/if}

<!-- A failed fetch says so. The alternative is an empty box, which is the
     failure nobody reports. -->
{#if failed}
	<p data-cy="agents-failed" style="--c:var(--color-gray-500); --size:0.8125rem">
		{$i18n.t('Your agents could not be loaded.')}
		<a href="/pages/workshop/agents" style="--td:underline">{$i18n.t('Open it directly')}</a>
		<span style="--op:0.6"> ({failed})</span>
	</p>
{/if}
