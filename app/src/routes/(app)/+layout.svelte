<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { onMount, tick, getContext } from 'svelte';
	import { openDB, deleteDB } from 'idb';
	import fileSaver from 'file-saver';
	const { saveAs } = fileSaver;

	import { goto, afterNavigate } from '$app/navigation';
	import { page } from '$app/stores';
	import { fade } from 'svelte/transition';

	import { initAnalytics, pageview } from '$lib/utils/analytics';

	import { getKnowledgeBases } from '$lib/apis/knowledge';
	import { getFunctions } from '$lib/apis/functions';
	import { loadModels, getToolServersData, getVersionUpdates } from '$lib/apis';
	import { getModelsStatus } from '$lib/apis/retrieval';
	import { getAllTags } from '$lib/apis/chats';
	import { getPrompts } from '$lib/apis/prompts';
	import { getTools } from '$lib/apis/tools';
	import { getBanners } from '$lib/apis/configs';
	import { getUserSettings } from '$lib/apis/users';

	import { WEBUI_VERSION } from '$lib/constants';
	import { compareVersion } from '$lib/utils';

	import {
		config,
		user,
		settings,
		models,
		prompts,
		knowledge,
		tools,
		functions,
		tags,
		banners,
		showSettings,
		showShortcuts,
		showChangesAndSetup,
		showDevMissionReminder,
		setupTriggerReason,
		temporaryChatEnabled,
		toolServers,
		showSearch
	} from '$lib/stores';

	import Sidebar from '$lib/components/layout/Sidebar.svelte';
	import SettingsModal from '$lib/components/chat/SettingsModal.svelte';
	import SetupDialog from '$lib/components/SetupDialog.svelte';
	import DevMissionReminderModal from '$lib/components/DevMissionReminderModal.svelte';
	import TrySageTutorial from '$lib/components/setup/TrySageTutorial.svelte';
	import AccountPending from '$lib/components/layout/Overlay/AccountPending.svelte';
	import AccountExpired from '$lib/components/layout/Overlay/AccountExpired.svelte';
	import UpdateInfoToast from '$lib/components/layout/UpdateInfoToast.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import TrySageBanner from '$lib/components/TrySageBanner.svelte';

	const i18n = getContext('i18n');

	let loaded = false;
	let DB = null;
	let localDBChats = [];

	let version;
	let modelDownloadPollTimer: ReturnType<typeof setInterval> | null = null;
	let devMissionNagTimer: ReturnType<typeof setTimeout> | null = null;

	onMount(async () => {
		if ($user === undefined || $user === null) {
			await goto('/auth');
		} else if (['user', 'admin', 'facilitator', 'temporary'].includes($user?.role)) {
			try {
				// Check if IndexedDB exists
				DB = await openDB('Chats', 1);

				if (DB) {
					const chats = await DB.getAllFromIndex('chats', 'timestamp');
					localDBChats = chats.map((item, idx) => chats[chats.length - 1 - idx]);

					if (localDBChats.length === 0) {
						await deleteDB('Chats');
					}
				}

				console.log(DB);
			} catch (error) {
				// IndexedDB Not Found
			}

			const chatInputKeys = Object.keys(localStorage).filter((key) => key.startsWith('chat-input'));
			if (chatInputKeys.length > 0) {
				chatInputKeys.forEach((key) => {
					localStorage.removeItem(key);
				});
			}

			const userSettings = await getUserSettings('').catch((error) => {
				console.error(error);
				return null;
			});

			if (userSettings) {
				settings.set(userSettings.ui);
			} else {
				let localStorageSettings = {} as Parameters<(typeof settings)['set']>[0];

				try {
					localStorageSettings = JSON.parse(localStorage.getItem('settings') ?? '{}');
				} catch (e: unknown) {
					console.error('Failed to parse settings from localStorage', e);
				}

				settings.set(localStorageSettings);
			}

			// Another tab changed them (a star on the Agents page). This tab saves its
			// copy whole, so with an old one its next save would undo that change.
			new BroadcastChannel('user-settings').onmessage = ({ data }) => settings.set(data);

			// One wave, not a ladder. These four depend on $settings (above) but not on
			// each other, so awaiting them in sequence cost four serial round-trips of
			// boot time for nothing.
			const [modelList, bannerList, toolList, toolServerData] = await Promise.all([
				loadModels(),
				getBanners(''),
				getTools(''),
				getToolServersData($i18n, $settings?.toolServers ?? [])
			]);

			models.set(modelList);
			banners.set(bannerList);
			tools.set(toolList);
			toolServers.set(toolServerData);

			document.addEventListener('keydown', async function (event) {
				const isCtrlPressed = event.ctrlKey || event.metaKey; // metaKey is for Cmd key on Mac
				// Check if the Shift key is pressed
				const isShiftPressed = event.shiftKey;

				// Check if Ctrl  + K is pressed
				if (isCtrlPressed && event.key.toLowerCase() === 'k') {
					event.preventDefault();
					console.log('search');
					showSearch.set(!$showSearch);
				}

				// Check if Ctrl + Shift + O is pressed
				if (isCtrlPressed && isShiftPressed && event.key.toLowerCase() === 'o') {
					event.preventDefault();
					console.log('newChat');
					document.getElementById('sidebar-new-chat-button')?.click();
				}

				// Check if Shift + Esc is pressed
				if (isShiftPressed && event.key === 'Escape') {
					event.preventDefault();
					console.log('focusInput');
					document.getElementById('chat-input')?.focus();
				}

				// Check if Ctrl + Shift + ; is pressed
				if (isCtrlPressed && isShiftPressed && event.key === ';') {
					event.preventDefault();
					console.log('copyLastCodeBlock');
					const button = [...document.getElementsByClassName('copy-code-button')]?.at(-1);
					button?.click();
				}

				// Check if Ctrl + Shift + C is pressed
				if (isCtrlPressed && isShiftPressed && event.key.toLowerCase() === 'c') {
					event.preventDefault();
					console.log('copyLastResponse');
					const button = [...document.getElementsByClassName('copy-response-button')]?.at(-1);
					console.log(button);
					button?.click();
				}

				// Check if Ctrl + Shift + S is pressed
				if (isCtrlPressed && isShiftPressed && event.key.toLowerCase() === 's') {
					event.preventDefault();
					console.log('toggleSidebar');
					document.getElementById('sidebar-toggle-button')?.click();
				}

				// Check if Ctrl + Shift + Backspace is pressed
				if (
					isCtrlPressed &&
					isShiftPressed &&
					(event.key === 'Backspace' || event.key === 'Delete')
				) {
					event.preventDefault();
					console.log('deleteChat');
					document.getElementById('delete-chat-button')?.click();
				}

				// Check if Ctrl + . is pressed
				if (isCtrlPressed && event.key === '.') {
					event.preventDefault();
					console.log('openSettings');
					showSettings.set(!$showSettings);
				}

				// Check if Ctrl + / is pressed
				if (isCtrlPressed && event.key === '/') {
					event.preventDefault();

					showShortcuts.set(!$showShortcuts);
				}

				// Check if Ctrl + Shift + ' is pressed
				if (
					isCtrlPressed &&
					isShiftPressed &&
					(event.key.toLowerCase() === `'` || event.key.toLowerCase() === `"`)
				) {
					event.preventDefault();
					console.log('temporaryChat');

					if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
						temporaryChatEnabled.set(true);
					} else {
						temporaryChatEnabled.set(!$temporaryChatEnabled);
					}

					await goto('/');
					const newChatButton = document.getElementById('new-chat-button');
					setTimeout(() => {
						newChatButton?.click();
					}, 0);
				}
			});

			if ($user?.role === 'admin') {
				const hasChangelog = ($settings?.showChangelog ?? true) && ($settings?.version !== $config.version);
				const needsSetup = !($settings?.setupCompleted);
				const needsModels = needsSetup || $models.length === 0;
				const needsUsers = needsSetup && !($settings?.workingAlone);
				if (hasChangelog || needsSetup) {
					setupTriggerReason.set({ hasChangelog, needsModels, needsUsers, manualTrigger: false });
					showChangesAndSetup.set(true);
				}
			}

			// Dev mission reminder: admin signed up but still on production
			if ($user?.role === 'admin' && $settings?.devMissionSignup && !$config?.dev_mode) {
				showDevMissionReminder.set(true);
				startDevMissionNag();
			}

			if ($user?.role === 'admin' || ($user?.permissions?.chat?.temporary ?? true)) {
				if ($page.url.searchParams.get('temporary-chat') === 'true') {
					temporaryChatEnabled.set(true);
				}

				if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
					temporaryChatEnabled.set(true);
				}
			}

			// Check for version updates
			if ($user?.role === 'admin' && $config?.features?.enable_version_update_check) {
				// Check if the user has dismissed the update toast in the last 24 hours
				if (localStorage.dismissedUpdateToast) {
					const dismissedUpdateToast = new Date(Number(localStorage.dismissedUpdateToast));
					const now = new Date();

					if (now - dismissedUpdateToast > 24 * 60 * 60 * 1000) {
						checkForVersionUpdates();
					}
				} else {
					checkForVersionUpdates();
				}
			}
			await tick();

			// Poll for model download completion (admin only)
			if ($user?.role === 'admin') {
				startModelDownloadPoll();
			}
		}

		loaded = true;
	});

	function startModelDownloadPoll() {
		// Check once immediately, then poll every 10s if downloading
		checkModelDownloadStatus();
	}

	async function checkModelDownloadStatus() {
		try {
			const res = await getModelsStatus(localStorage.token);
			if (!res?.models) return;

			const { embedding, whisper } = res.models;
			const anyDownloading = [embedding, whisper].includes('downloading');

			if (anyDownloading && !modelDownloadPollTimer) {
				modelDownloadPollTimer = setInterval(checkModelDownloadStatus, 10000);
			}

			if (!anyDownloading && modelDownloadPollTimer) {
				clearInterval(modelDownloadPollTimer);
				modelDownloadPollTimer = null;

				// Only toast if at least one component is ready (download just finished)
				const readyCount = [embedding, whisper].filter((s) => s === 'ready').length;
				const errorCount = [embedding, whisper].filter((s) => s === 'error').length;

				if (readyCount > 0 && errorCount === 0) {
					toast.success($i18n.t('AI engine is ready'));
				} else if (errorCount > 0) {
					toast.error(
						$i18n.t('Some components failed to download: {{error}}', {
							error: res.models.error ?? 'unknown error'
						})
					);
				}
			}
		} catch {
			// Silently ignore — poll will retry
		}
	}

	const checkForVersionUpdates = async () => {
		version = await getVersionUpdates('').catch((error) => {
			return {
				current: WEBUI_VERSION,
				latest: WEBUI_VERSION
			};
		});
	};

	const devMissionNags = [
		'Still in production mode. Your terminal misses you.',
		'That CLI is not going to install itself. brew tap sage-is/apps && brew install ai-ui',
		'Friendly reminder: you swore an oath to open a terminal.',
		'Dev mode is two commands away. Just saying.',
		'Production is for users. You signed up to be a builder.',
		'ai-ui dev. That is it. Copy, paste, done.'
	];

	function startDevMissionNag() {
		scheduleNextNag();
	}

	function scheduleNextNag() {
		if (devMissionNagTimer) clearTimeout(devMissionNagTimer);
		// Random delay between 30–60 minutes
		const delay = (30 + Math.random() * 30) * 60 * 1000;
		devMissionNagTimer = setTimeout(() => {
			// Stop nagging if they opted out or switched to dev mode
			if (!$settings?.devMissionSignup || $config?.dev_mode) {
				devMissionNagTimer = null;
				return;
			}
			const msg = devMissionNags[Math.floor(Math.random() * devMissionNags.length)];
			toast.info($i18n.t(msg), { duration: 8000 });
			scheduleNextNag();
		}, delay);
	}

	function stopDevMissionNag() {
		if (devMissionNagTimer) {
			clearTimeout(devMissionNagTimer);
			devMissionNagTimer = null;
		}
	}

	// Clean up nag timer if setting changes
	$: if (!$settings?.devMissionSignup || $config?.dev_mode) {
		stopDevMissionNag();
	}

	// Analytics shim. `initAnalytics` is idempotent and gated on the
	// presence of `$config.analytics.*` blocks, so this re-runs safely
	// whenever the config store re-emits (admin edits, hot-reload).
	$: if ($config) initAnalytics();

	// Virtual pageview on every SvelteKit client-side navigation.
	// SvelteKit does not fire a native browser pageview on SPA route
	// transitions, so analytics providers would under-count without this.
	afterNavigate(({ to }) => {
		if (to) pageview(to.url.pathname);
	});
</script>

<SettingsModal bind:show={$showSettings} />
<SetupDialog bind:show={$showChangesAndSetup} />
<DevMissionReminderModal bind:show={$showDevMissionReminder} />
<TrySageTutorial />

{#if version && compareVersion(version.latest, version.current) && ($settings?.showUpdateToast ?? true)}
	<div style="--pos:absolute; --bottom:2rem; --right:2rem; --z:50" in:fade={{ duration: 100 }}>
		<UpdateInfoToast
			{version}
			on:close={() => {
				localStorage.setItem('dismissedUpdateToast', Date.now().toString());
				version = null;
			}}
		/>
	</div>
{/if}

{#if $user}
	<TrySageBanner />
	<div style="--pos:relative" class="app">
		<div
			style="--bg:var(--white); --br: 1rem; --shadow:6; --bgc:#fff; --dark-bgc:var(--color-gray-900); --h:100vh; --maxh:100dvh; --of:auto; --d:flex; --fd:row; --jc:flex-end"
		>
			{#if !['user', 'admin', 'facilitator', 'temporary'].includes($user?.role)}
				<AccountPending />
			{:else if $user?.role === 'temporary' && $user?.info?.temporary?.expires_at && $user.info.temporary.expires_at * 1000 < Date.now()}
				<AccountExpired />
			{:else}
				{#if localDBChats.length > 0}
					<div style="--pos:fixed; --w:100%; --h:100%; --d:flex; --z:50">
						<div
							style="--pos:absolute; --w:100%; --h:100%; backdrop-filter:blur(12px); --bgc:rgb(255 255 255 / 0.2); --dark-bgc:rgb(23 23 23 / 0.5); --d:flex; --jc:center"
						>
							<div style="--m:auto; --pb:11rem; --d:flex; --fd:column; --jc:center">
								<div style="--maxw:28rem">
									<div style="--ta:center; --dark-c:#fff; --size:1.5rem; --weight:500; --z:50">
										Important Update<br /> Action Required for Chat Log Storage
									</div>

									<div
										style="--mt:1rem; --ta:center; --size:0.8rem; --dark-c:var(--color-gray-200); --w:100%"
									>
										{$i18n.t(
											"Saving chat logs directly to your browser's storage is no longer supported. Please take a moment to download and delete your chat logs by clicking the button below. Don't worry, you can easily re-import your chat logs to the backend through"
										)}
										<span style="--weight:600; --dark-c:#fff"
											>{$i18n.t('Settings')} > {$i18n.t('Chats')} > {$i18n.t('Import Chats')}</span
										>. {$i18n.t(
											'This ensures that your valuable conversations are securely saved to your backend database. Thank you!'
										)}
									</div>

									<div
										style="--mt:1.5rem; --mx:auto; --pos:relative; --w:fit-content"
										class="group"
									>
										<button
											style="--pos:relative; --z:20; --d:flex; --px:1.2rem; --py:0.5rem; --radius:9999px; --bgc:#fff;  --bc:var(--color-gray-100); --dark-bs:none; --hvr-bgc:var(--color-gray-100); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1); --weight:500; --size:0.8rem"
											on:click={async () => {
												let blob = new Blob([JSON.stringify(localDBChats)], {
													type: 'application/json'
												});
												saveAs(blob, `chat-export-${Date.now()}.json`);

												const tx = DB.transaction('chats', 'readwrite');
												await Promise.all([tx.store.clear(), tx.done]);
												await deleteDB('Chats');

												localDBChats = [];
											}}
										>
											Download & Delete
										</button>

										<button
											style="--size:0.6rem; --ta:center; --w:100%; --mt:0.5rem; --c:var(--color-gray-400); --td:underline"
											on:click={async () => {
												localDBChats = [];
											}}>{$i18n.t('Close')}</button
										>
									</div>
								</div>
							</div>
						</div>
					</div>
				{/if}

				<Sidebar />

				{#if loaded}
					<slot />
				{:else}
					<div style="--w:100%; --fx:1 1 0%; --h:100%; --d:flex; --ai:center; --jc:center">
						<Spinner className="size-5" />
					</div>
				{/if}
			{/if}
		</div>
	</div>
{/if}

<style>
	.loading {
		display: inline-block;
		clip-path: inset(0 1ch 0 0);
		animation: l 1s steps(3) infinite;
		letter-spacing: -0.5px;
	}

	@keyframes l {
		to {
			clip-path: inset(0 -1ch 0 0);
		}
	}

	pre[class*='language-'] {
		position: relative;
		overflow: auto;

		/* make space  */
		margin: 5px 0;
		padding: 1.75rem 0 1.75rem 1rem;
		border-radius: 10px;
	}

	pre[class*='language-'] button {
		position: absolute;
		top: 5px;
		right: 5px;

		font-size: 0.9rem;
		padding: 0.15rem;
		background-color: #828282;

		border: ridge 1px #7b7b7c;
		border-radius: 5px;
		text-shadow: #c4c4c4 0 0 2px;
	}

	pre[class*='language-'] button:hover {
		cursor: pointer;
		background-color: #bcbabb;
	}
</style>
