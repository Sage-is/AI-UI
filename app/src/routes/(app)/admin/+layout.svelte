<script lang="ts">
	import { onMount, getContext } from 'svelte';
	import { goto } from '$app/navigation';
	import Icon from '$lib/components/Icon.svelte';
	import RuntimeNotice from '$lib/components/admin/RuntimeNotice.svelte';

	import { WEBUI_NAME, showSidebar, user } from '$lib/stores';
		import { page } from '$app/stores';

	const i18n = getContext('i18n');

	let loaded = false;

	onMount(async () => {
		if ($user?.role !== 'admin' && $user?.role !== 'facilitator') {
			await goto('/');
		}
		loaded = true;
	});
</script>

<svelte:head>
	<title>
		{$i18n.t('Admin Panel')} • {$WEBUI_NAME}
	</title>
</svelte:head>

{#if loaded}
	<div
		style="--d:flex; --fd:column; --w:100%; --h:100vh; --maxh:100dvh; --tdn:200ms; --ttf:cubic-bezier(0.4, 0, 0.2, 1); --maxw:100%; --transition:max-width var(--tdn) var(--ttf); {$showSidebar
			? '--maxw:calc(100% - 280px)'
			: ''}"
	>
		<nav style="--px:0.625rem; --pt:0.2rem; backdrop-filter:blur(24px)" class="drag-region">
			<div style="--d:flex; --ai:center; --g:0.2rem">
				<div
					style="--d:flex; --fx:none; --ai:center; --as:flex-end; {$showSidebar ? '--d:none' : ''}"
					class={$showSidebar ? 'md:hidden' : ''}
				>
					<button
						id="sidebar-toggle-button"
						style="--cur:pointer; --p:0.4rem; --d:flex; --radius:0.6rem; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-850); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
						on:click={() => {
							showSidebar.set(!$showSidebar);
						}}
						aria-label="Toggle Sidebar"
					>
						<div style="--m:auto; --as:center">
							<Icon name="menu-lines" className="size-5" strokeWidth="2" />
						</div>
					</button>
				</div>

				<div style="--d:flex; --w:100%">
					<div
						style="--d:flex; --g:0.2rem; --ofx:auto; --w:fit-content; --ta:center; --size:0.8rem; --weight:500; --radius:9999px; --bgc:transparent; --pt:0.2rem"
						class="scrollbar-none"
					>
						{#if $user?.role === 'admin'}
							<a
								style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
								class={$page.url.pathname.includes('/admin/settings')
									? ''
									: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
								href="/admin/settings">{$i18n.t('Settings')}</a
							>
						{/if}
						<a
							style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
							class={$page.url.pathname === '/admin' || $page.url.pathname.includes('/admin/users')
								? ''
								: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
							href="/admin">{$i18n.t('Users')}</a
						>

						{#if $user?.role === 'admin'}
							<a
								style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
								class={$page.url.pathname.includes('/admin/evaluations')
									? ''
									: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
								href="/admin/evaluations">{$i18n.t('Evaluations')}</a
							>

							<a
								style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
								class={$page.url.pathname.includes('/admin/functions')
									? ''
									: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
								href="/admin/functions">{$i18n.t('Functions')}</a
							>

							<a
								style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
								class={$page.url.pathname.includes('/admin/sprigs')
									? ''
									: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
								href="/admin/sprigs">{$i18n.t('Sprigs')}</a
							>

							<a
								style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
								class={$page.url.pathname.includes('/admin/diagnostics')
									? ''
									: 'text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white'}
								href="/admin/diagnostics">{$i18n.t('Diagnostics')}</a
							>

							<!-- Server-rendered pages, not SvelteKit routes: reload to leave the SPA.
							     Pages is the index of every one, Sites included while embed is on. -->
							{#each [['/pages/admin/privacy', $i18n.t('Privacy')], ['/pages/', $i18n.t('Pages')]] as [href, label]}
								<a
									style="--minw:fit-content; --p:0.4rem; --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
									class="text-gray-300 dark:text-gray-600 hover:text-gray-700 dark:hover:text-white"
									data-sveltekit-reload
									{href}>{label}</a
								>
							{/each}
						{/if}
					</div>
				</div>
			</div>
		</nav>

		<div style="--pb:0.2rem; --px:16px; --fx:1 1 0%; --maxh:100%; --ofy:auto">
			<RuntimeNotice />
			<slot />
		</div>
	</div>
{/if}
