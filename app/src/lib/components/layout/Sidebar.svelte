<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';

	import { goto } from '$app/navigation';
	import {
		user,
		chats,
		settings,
		showSettings,
		chatId,
		tags,
		showSidebar,
		showSearch,
		mobile,
		showArchivedChats,
		pinnedChats,
		scrollPaginationEnabled,
		currentChatPage,
		temporaryChatEnabled,
		spaces,
		socket,
		config,
		isApp,
		models,
		selectedFolder,
		sharedWithMeChats,
		sharedByMeChats
	} from '$lib/stores';
	import { slide } from 'svelte/transition';
	import { quintOut } from 'svelte/easing';
	import { onMount, getContext, tick, onDestroy } from 'svelte';

	const i18n: any = getContext('i18n');

	import {
		getChatList,
		getAllTags,
		getPinnedChatList,
		toggleChatPinnedStatusById,
		getChatById,
		updateChatFolderIdById,
		importChat
	} from '$lib/apis/chats';
	import {
		createNewFolder,
		getFolders,
		updateFolderParentIdById
	} from '$lib/apis/folders';
	import { getBranding } from '$lib/apis/configs';
	import { WEBUI_BASE_URL } from '$lib/constants';

	import ArchivedChatsModal from './ArchivedChatsModal.svelte';
	import UserMenu from './Sidebar/UserMenu.svelte';
	import ChatItem from './Sidebar/ChatItem.svelte';
	import Spinner from '../common/Spinner.svelte';
	import Loader from '../common/Loader.svelte';
	import AddFilesPlaceholder from '../AddFilesPlaceholder.svelte';
	import Folder from '../common/Folder.svelte';
	import Icon from '$lib/components/Icon.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import Folders from './Sidebar/Folders.svelte';
	import { getSpaces, createNewSpace } from '$lib/apis/spaces';
	import { getChatsSharedWithMe, getChatsSharedByMe } from '$lib/apis/chat-shares';
	import SpaceModal from './Sidebar/SpaceModal.svelte';
	import SharedWithMeList from './Sidebar/SharedWithMeList.svelte';
	import SharedByMeList from './Sidebar/SharedByMeList.svelte';
	import SpaceItem from './Sidebar/SpaceItem.svelte';
	import SearchModal from './SearchModal.svelte';
	import FolderModal from './Sidebar/Folders/FolderModal.svelte';
	import { held, MARK, offer, over, PLACE, watchDragging } from '$lib/utils/dragging';

	const BREAKPOINT = 768;

	let navElement;
	let shiftKey = false;

	let branding: { logo_url?: string; logo_dark_url?: string } = {};
	let selectedChatId = null;
	let showPinnedChat = true;
	let showFolders = true;

	let showCreateSpace = false;
	let showSharedWithMe = false;
	let showSharedByMe = false;

	// Pagination variables
	const CHATS_PER_PAGE = 60; // routers/chats.py
	let chatListLoading = false;
	let allChatsLoaded = false;

	let showCreateFolderModal = false;
	let folders: Record<string, any> = {};
	let newFolderId = null;

	const initFolders = async () => {
		const folderList = await getFolders(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return [];
		});

		folders = {};

		// First pass: Initialize all folder entries
		for (const folder of folderList) {
			// Ensure folder is added to folders with its data
			folders[folder.id] = { ...(folders[folder.id] || {}), ...folder };

			if (newFolderId && folder.id === newFolderId) {
				folders[folder.id].new = true;
				newFolderId = null;
			}
		}

		// Second pass: Tie child folders to their parents
		for (const folder of folderList) {
			if (folder.parent_id) {
				// Ensure the parent folder is initialized if it doesn't exist
				if (!folders[folder.parent_id]) {
					folders[folder.parent_id] = {}; // Create a placeholder if not already present
				}

				// Initialize childrenIds array if it doesn't exist and add the current folder id
				folders[folder.parent_id].childrenIds = folders[folder.parent_id].childrenIds
					? [...folders[folder.parent_id].childrenIds, folder.id]
					: [folder.id];

				// Sort the children by updated_at field
				folders[folder.parent_id].childrenIds.sort((a, b) => {
					return folders[b].updated_at - folders[a].updated_at;
				});
			}
		}
	};

	// The whole list goes away and comes back. Each folder keeps its own open or closed.
	const setShowFolders = (show: boolean) => {
		showFolders = show;
		localStorage.setItem('showFolders', String(show));
	};

	const createFolder = async ({ name, data }) => {
		if (name === '') {
			toast.error($i18n.t('Folder name cannot be empty.'));
			return;
		}

		const rootFolders = Object.values(folders).filter((folder) => folder.parent_id === null);
		if (rootFolders.find((folder) => folder.name.toLowerCase() === name.toLowerCase())) {
			// If a folder with the same name already exists, append a number to the name
			let i = 1;
			while (
				rootFolders.find((folder) => folder.name.toLowerCase() === `${name} ${i}`.toLowerCase())
			) {
				i++;
			}

			name = `${name} ${i}`;
		}

		// Add a dummy folder to the list to show the user that the folder is being created
		const tempId = uuidv4();
		folders = {
			...folders,
			tempId: {
				id: tempId,
				name: name,
				created_at: Date.now(),
				updated_at: Date.now()
			}
		};

		const res = await createNewFolder(localStorage.token, {
			name,
			data
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			// newFolderId = res.id;
			setShowFolders(true);
			await initFolders();
		}
	};

	const initSpaces = async () => {
		await spaces.set(await getSpaces(localStorage.token));
	};

	// Reads the list again as far as it is open, so whoever scrolled down to March stays there.
	const initChatList = async () => {
		tags.set(await getAllTags(localStorage.token));
		pinnedChats.set(await getPinnedChatList(localStorage.token));
		initFolders();
		initSharedChats();

		const open = $currentChatPage;
		allChatsLoaded = false;

		const pages = Array.from({ length: open }, (_, i) => getChatList(localStorage.token, i + 1));
		await chats.set((await Promise.all(pages)).flat());
		currentChatPage.set(open);

		// Enable pagination
		scrollPaginationEnabled.set(true);
	};

	const initSharedChats = async () => {
		try {
			sharedWithMeChats.set(await getChatsSharedWithMe(localStorage.token));
		} catch {
			sharedWithMeChats.set([]);
		}
		try {
			sharedByMeChats.set(await getChatsSharedByMe(localStorage.token));
		} catch {
			sharedByMeChats.set([]);
		}
	};

	const loadMoreChats = async () => {
		chatListLoading = true;

		currentChatPage.set($currentChatPage + 1);

		let newChatList = [];

		newChatList = await getChatList(localStorage.token, $currentChatPage);

		// A message somewhere else moves a chat up, and this page then starts with one already here.
		const here = new Set(($chats ?? []).map((chat) => chat.id));
		await chats.set([...($chats ?? []), ...newChatList.filter((chat: any) => !here.has(chat.id))]);
		// once the bottom of the list has been reached (no results) there is no need to continue querying
		allChatsLoaded = newChatList.length === 0;

		chatListLoading = false;
	};

	const importChatHandler = async (items, pinned = false, folderId = null) => {
		console.log('importChatHandler', items, pinned, folderId);
		for (const item of items) {
			console.log(item);
			if (item.chat) {
				await importChat(
					localStorage.token,
					item.chat,
					item?.meta ?? {},
					pinned,
					folderId,
					item?.created_at ?? null,
					item?.updated_at ?? null
				);
			}
		}

		initChatList();
	};

	const inputFilesHandler = async (files) => {
		console.log(files);

		for (const file of files) {
			const reader = new FileReader();
			reader.onload = async (e) => {
				const content = e.target.result;

				try {
					const chatItems = JSON.parse(content);
					importChatHandler(chatItems);
				} catch {
					toast.error($i18n.t(`Invalid file format.`));
				}
			};

			reader.readAsText(file);
		}
	};

	const tagEventHandler = async (type, tagName, chatId) => {
		console.log(type, tagName, chatId);
		if (type === 'delete') {
			initChatList();
		} else if (type === 'add') {
			initChatList();
		}
	};

	// --- Date group collapse state ---
	type ChatGroup = { timeRange: string; chats: any[] };

	const groupChatsByTimeRange = (chatList: any[]): ChatGroup[] => {
		const groups: ChatGroup[] = [];
		for (const chat of chatList) {
			const last = groups[groups.length - 1];
			if (last && last.timeRange === chat.time_range) {
				last.chats.push(chat);
			} else {
				groups.push({ timeRange: chat.time_range, chats: [chat] });
			}
		}
		return groups;
	};

	$: groupedChats = $chats ? groupChatsByTimeRange($chats) : [];

	let collapsedDateGroups: Record<string, boolean> = {};

	const loadCollapsedDateGroups = () => {
		try {
			const stored = localStorage.getItem('collapsedDateGroups');
			if (stored) {
				collapsedDateGroups = JSON.parse(stored);
			}
		} catch {}
	};

	const persistCollapsedDateGroups = () => {
		localStorage.setItem('collapsedDateGroups', JSON.stringify(collapsedDateGroups));
	};

	const toggleDateGroup = (timeRange: string) => {
		if (collapsedDateGroups[timeRange]) {
			delete collapsedDateGroups[timeRange];
		} else {
			collapsedDateGroups[timeRange] = true;
		}
		collapsedDateGroups = collapsedDateGroups; // trigger reactivity
		persistCollapsedDateGroups();
	};

	// Auto-expand group containing active chat (only when chatId changes)
	let prevAutoExpandChatId: string | null = null;
	$: if ($chatId && $chatId !== prevAutoExpandChatId && groupedChats.length > 0) {
		prevAutoExpandChatId = $chatId;
		for (const group of groupedChats) {
			if (group.chats.some((c) => c.id === $chatId) && collapsedDateGroups[group.timeRange]) {
				delete collapsedDateGroups[group.timeRange];
				collapsedDateGroups = collapsedDateGroups;
				persistCollapsedDateGroups();
				break;
			}
		}
	} else if (!$chatId) {
		prevAutoExpandChatId = null;
	}

	$: allDateGroupsCollapsed =
		groupedChats.length > 0 && groupedChats.every((g) => collapsedDateGroups[g.timeRange]);

	const foldAllDateGroups = () => {
		for (const group of groupedChats) {
			collapsedDateGroups[group.timeRange] = true;
		}
		collapsedDateGroups = collapsedDateGroups;
		persistCollapsedDateGroups();
	};

	const unfoldAllDateGroups = () => {
		collapsedDateGroups = {};
		persistCollapsedDateGroups();
	};

	let draggedOver = false;

	const onDragOver = (e) => {
		e.preventDefault();

		// Check if a file is being draggedOver.
		if (e.dataTransfer?.types?.includes('Files')) {
			draggedOver = true;
		} else {
			draggedOver = false;
		}
	};

	const onDragLeave = () => {
		draggedOver = false;
	};

	const onDrop = async (e) => {
		e.preventDefault();
		console.log(e); // Log the drop event

		// Perform file drop check and handle it accordingly
		if (e.dataTransfer?.files) {
			const inputFiles = Array.from(e.dataTransfer?.files);

			if (inputFiles && inputFiles.length > 0) {
				console.log(inputFiles); // Log the dropped files
				inputFilesHandler(inputFiles); // Handle the dropped files
			}
		}

		draggedOver = false; // Reset draggedOver status after drop
	};

	let touchstart;
	let touchend;

	function checkDirection() {
		const screenWidth = window.innerWidth;
		const swipeDistance = Math.abs(touchend.screenX - touchstart.screenX);
		if (touchstart.clientX < 40 && swipeDistance >= screenWidth / 8) {
			if (touchend.screenX < touchstart.screenX) {
				showSidebar.set(false);
			}
			if (touchend.screenX > touchstart.screenX) {
				showSidebar.set(true);
			}
		}
	}

	const onTouchStart = (e) => {
		touchstart = e.changedTouches[0];
		console.log(touchstart.clientX);
	};

	const onTouchEnd = (e) => {
		touchend = e.changedTouches[0];
		checkDirection();
	};

	const onKeyDown = (e) => {
		if (e.key === 'Shift') {
			shiftKey = true;
		}
	};

	const onKeyUp = (e) => {
		if (e.key === 'Shift') {
			shiftKey = false;
		}
	};

	const onFocus = () => {};

	const onBlur = () => {
		shiftKey = false;
		selectedChatId = null;
	};

	onMount(async () => {
		showPinnedChat = localStorage?.showPinnedChat ? localStorage.showPinnedChat === 'true' : true;
		showFolders = localStorage?.showFolders !== 'false';
		showSharedWithMe = localStorage?.showSharedWithMe
			? localStorage.showSharedWithMe === 'true'
			: false;
		showSharedByMe = localStorage?.showSharedByMe ? localStorage.showSharedByMe === 'true' : false;
		loadCollapsedDateGroups();

		// Load branding for sidebar logo
		try {
			branding = await getBranding();
		} catch (err) {
			console.error('Failed to load branding:', err);
		}

		mobile.subscribe((value) => {
			if ($showSidebar && value) {
				showSidebar.set(false);
			}

			if ($showSidebar && !value) {
				const navElement = document.getElementsByTagName('nav')[0];
				if (navElement) {
					navElement.style['-webkit-app-region'] = 'drag';
				}
			}

			if (!$showSidebar && !value) {
				showSidebar.set(true);
			}
		});

		showSidebar.set(!$mobile ? localStorage.sidebar === 'true' : false);
		showSidebar.subscribe((value) => {
			localStorage.sidebar = value;

			// nav element is not available on the first render
			const navElement = document.getElementsByTagName('nav')[0];

			if (navElement) {
				if ($mobile) {
					if (!value) {
						navElement.style['-webkit-app-region'] = 'drag';
					} else {
						navElement.style['-webkit-app-region'] = 'no-drag';
					}
				} else {
					navElement.style['-webkit-app-region'] = 'drag';
				}
			}
		});

		chats.subscribe((value) => {
			initFolders();
			// A message puts the list back to its first page. When that page is full, more follow.
			if (value?.length === CHATS_PER_PAGE) allChatsLoaded = false;
		});

		await initSpaces();
		await initChatList();

		window.addEventListener('keydown', onKeyDown);
		window.addEventListener('keyup', onKeyUp);

		window.addEventListener('touchstart', onTouchStart);
		window.addEventListener('touchend', onTouchEnd);

		window.addEventListener('focus', onFocus);
		window.addEventListener('blur', onBlur);

		const dropZone = document.getElementById('sidebar');

		dropZone?.addEventListener('dragover', onDragOver);
		dropZone?.addEventListener('drop', onDrop);
		dropZone?.addEventListener('dragleave', onDragLeave);
	});

	onMount(watchDragging);

	onDestroy(() => {
		window.removeEventListener('keydown', onKeyDown);
		window.removeEventListener('keyup', onKeyUp);

		window.removeEventListener('touchstart', onTouchStart);
		window.removeEventListener('touchend', onTouchEnd);

		window.removeEventListener('focus', onFocus);
		window.removeEventListener('blur', onBlur);

		const dropZone = document.getElementById('sidebar');

		dropZone?.removeEventListener('dragover', onDragOver);
		dropZone?.removeEventListener('drop', onDrop);
		dropZone?.removeEventListener('dragleave', onDragLeave);
	});
</script>

<ArchivedChatsModal
	bind:show={$showArchivedChats}
	onUpdate={async () => {
		await initChatList();
	}}
/>

<SpaceModal
	bind:show={showCreateSpace}
	onSubmit={async ({ name, access_control }) => {
		const res = await createNewSpace(localStorage.token, {
			name: name,
			access_control: access_control
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			$socket.emit('join-spaces', { auth: { token: $user?.token } });
			await initSpaces();
			showCreateSpace = false;
		}
	}}
/>

<FolderModal
	bind:show={showCreateFolderModal}
	onSubmit={async (folder) => {
		await createFolder(folder);
		showCreateFolderModal = false;
	}}
/>

<!-- svelte-ignore a11y-no-static-element-interactions -->

{#if $showSidebar}
	<div
		style="--pos:fixed; --d-md:none; --z:40; --top:0; --right:0; --left:0; --bottom:0; --bgc:rgb(0 0 0 / 0.6); --w:100%; --minh:100vh; --h:100vh; --d:flex; --jc:center; --of:hidden; overscroll-behavior:contain"
		class={$isApp ? ' ml-[4.5rem] md:ml-0' : ''}
		on:mousedown={() => {
			showSidebar.set(!$showSidebar);
		}}
	/>
{/if}

<SearchModal
	bind:show={$showSearch}
	onClose={() => {
		if ($mobile) {
			showSidebar.set(false);
		}
	}}
/>
<div
	bind:this={navElement}
	id="sidebar"
	style="--h:100dvh; --us:none; --fs:0; --bgc:var(--color-gray-50); --c:var(--color-gray-900); --dark-bgc:var(--color-gray-950); --dark-c:var(--color-gray-200); --size:0.8rem; --pos:fixed; --z:50; --top:0; --left:0; --ofx:hidden;"
	class="{$showSidebar
		? 'md:relative w-[280px] max-w-[280px]'
		: '-translate-x-[280px] w-[0px]'} {$isApp
		? `ml-[4.5rem] md:ml-0 `
		: 'transition-width duration-200 ease-in-out'}"
	data-state={$showSidebar}
>
	<div
		style="--py:0.5rem; --my:auto; --d:flex; --fd:column; --jc:space-between; --h:100vh; --maxh:100dvh; --ofx:hidden; --z:50"
		class={$showSidebar ? '' : 'invisible'}
	>
		<div
			style="--px:0.4rem; --d:flex; --jc:space-between; --g:0.2rem; --c:var(--color-gray-600); --dark-c:var(--color-gray-400)"
		>
			<button
				id="sidebar-toggle-button"
				style="--cur:pointer; --p:7px; --d:flex; --radius:0.6rem; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
				on:click={() => {
					showSidebar.set(!$showSidebar);
				}}
			>
				<div style="--m:auto; --as:center">
					<Icon name="menu-lines" className="size-[1.2rem]" strokeWidth="2" />
				</div>
			</button>

			<a
				id="sidebar-new-chat-button"
				style="--d:flex; --jc:space-between; --ai:center; --fx:1 1 0%; --radius:0.5rem; --px:0.5rem; --py:0.2rem; --h:100%; --ta:right; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
				class="no-drag-region"
				href="/"
				draggable="false"
				on:click={async () => {
					selectedChatId = null;
					selectedFolder.set(null);

					if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
						await temporaryChatEnabled.set(true);
					} else {
						await temporaryChatEnabled.set(false);
					}

					setTimeout(() => {
						if ($mobile) {
							showSidebar.set(false);
						}
					}, 0);
				}}
			>
				<div style="--d:flex; --ai:center">
					<div style="--as:center; --mx:0.4rem">
						<img
							crossorigin="anonymous"
							src={branding?.logo_url || `${WEBUI_BASE_URL}/static/icons/favicon.png`}
							style="--w:1.2rem; --h:1.2rem; --translatex:-0.4rem; --radius:9999px"
							class="sidebar-new-chat-icon"
							alt="logo"
						/>
					</div>
					<div
						style="--as:center; --size:0.8rem; --c:var(--color-gray-850); --dark-c:#fff"
						class="font-primary"
					>
						{$i18n.t('New Chat')}
					</div>
				</div>

				<div>
					<Icon name="pencil-square" className=" size-5" strokeWidth="2" />
				</div>
			</a>
		</div>

		<!-- {#if $user?.role === 'admin'}
			<div style="--px:0.4rem; --d:flex; --jc:center; --c:var(--color-gray-800); --dark-c:var(--color-gray-200)">
				<a
					style="--fg:1; --d:flex; --ai:center; --g:0.6rem; --radius:0.5rem; --px:0.5rem; --py:7px; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
					href="/home"
					on:click={() => {
						selectedChatId = null;
						chatId.set('');

						if ($mobile) {
							showSidebar.set(false);
						}
					}}
					draggable="false"
				>
					<div style="--as:center">
						<Icon name="home" strokeWidth="2" className="size-[1.1rem]" />
					</div>

					<div style="--d:flex; --as:center; --translatey:0.5px">
						<div style="--as:center; --weight:500; --size:0.8rem"
	class="font-primary">{$i18n.t('Home')}</div>
					</div>
				</a>
			</div>
		{/if} -->

		<div
			style="--px:0.4rem; --d:flex; --jc:center; --c:var(--color-gray-800); --dark-c:var(--color-gray-200)"
		>
			<button
				style="--fg:1; --d:flex; --ai:center; --g:0.6rem; --radius:0.5rem; --px:0.5rem; --py:7px; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1); --oe:2px solid transparent"
				on:click={() => {
					showSearch.set(true);
				}}
				draggable="false"
			>
				<div style="--as:center">
					<Icon name="search" strokeWidth="2" className="size-[1.1rem]" />
				</div>

				<div style="--d:flex; --as:center; --translatey:0.5px">
					<div style="--as:center; --size:0.8rem" class="font-primary">{$i18n.t('Search')}</div>
				</div>
			</button>
		</div>

		{#if ($config?.features?.enable_notes ?? false) && ($user?.role === 'admin' || ($user?.permissions?.features?.notes ?? true))}
			<div
				style="--px:0.4rem; --d:flex; --jc:center; --c:var(--color-gray-800); --dark-c:var(--color-gray-200)"
			>
				<a
					style="--fg:1; --d:flex; --ai:center; --g:0.6rem; --radius:0.5rem; --px:0.5rem; --py:7px; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
					href="/notes"
					on:click={() => {
						selectedChatId = null;
						chatId.set('');

						if ($mobile) {
							showSidebar.set(false);
						}
					}}
					draggable="false"
				>
					<div style="--as:center">
						<Icon name="document-text" className="size-4" />
					</div>

					<div style="--d:flex; --as:center; --translatey:0.5px">
						<div style="--as:center; --size:0.8rem" class="font-primary">{$i18n.t('Notes')}</div>
					</div>
				</a>
			</div>
		{/if}

		{#if $user?.role === 'admin' || $user?.permissions?.workshop?.models || $user?.permissions?.workshop?.knowledge || $user?.permissions?.workshop?.prompts}
			<div
				style="--px:0.4rem; --d:flex; --jc:center; --c:var(--color-gray-800); --dark-c:var(--color-gray-200)"
			>
				<a
					style="--fg:1; --d:flex; --ai:center; --g:0.6rem; --radius:0.5rem; --px:0.5rem; --py:7px; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
					href="/workshop"
					on:click={() => {
						selectedChatId = null;
						chatId.set('');

						if ($mobile) {
							showSidebar.set(false);
						}
					}}
					draggable="false"
				>
					<div style="--as:center">
						<Icon name="squares-plus" className="size-[1.1rem]" strokeWidth="2" />
					</div>

					<div style="--d:flex; --as:center; --translatey:0.5px">
						<div style="--as:center; --size:0.8rem" class="font-primary">
							{$i18n.t('Workshop')}
						</div>
					</div>
				</a>
			</div>
		{/if}

		<div style="--pos:relative; --d:flex; --fd:column; --fx:1 1 0%; --ofy:auto; --ofx:hidden">
			{#if ($models ?? []).length > 0 && ($settings?.pinnedModels ?? []).length > 0}
				<div style="--mt:0.125rem">
					{#each $settings.pinnedModels as modelId (modelId)}
						{@const model = $models.find((model) => model.id === modelId && !model?.info?.meta?.hidden)}
						{#if model}
							<div
								style="--px:0.4rem; --d:flex; --jc:center; --c:var(--color-gray-800); --dark-c:var(--color-gray-200)"
							>
								<a
									style="--fg:1; --d:flex; --ai:center; --g:0.625rem; --radius:0.5rem; --px:0.5rem; --py:7px; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
									href="/?model={modelId}"
									on:click={() => {
										selectedChatId = null;
										chatId.set('');

										if ($mobile) {
											showSidebar.set(false);
										}
									}}
									draggable="false"
								>
									<div style="--as:center; --fs:0">
										<img
											crossorigin="anonymous"
											src={model?.info?.meta?.profile_image_url ??
												branding?.logo_url ??
												`${WEBUI_BASE_URL}/static/icons/favicon.png`}
											style="--w:1.2rem; --h:1.2rem; --radius:9999px; --translatex:-0.5px"
											alt="logo"
										/>
									</div>

									<div style="--d:flex; --as:center; --translatey:0.5px">
										<div style="--as:center; --size:0.8rem; --line-clamp:1" class="font-primary">
											{model?.name ?? modelId}
										</div>
									</div>
								</a>
							</div>
						{/if}
					{/each}
				</div>
			{/if}

			{#if $config?.features?.enable_spaces && ($user?.role === 'admin' || $user?.role === 'facilitator' || $spaces.length > 0)}
				<Folder
					className="px-2 mt-0.5"
					name={$i18n.t('Spaces')}
					dragAndDrop={false}
					onAdd={async () => {
						if ($user?.role === 'admin' || $user?.role === 'facilitator') {
							await tick();

							setTimeout(() => {
								showCreateSpace = true;
							}, 0);
						}
					}}
					onAddLabel={$i18n.t('Create Space')}
				>
					{#each $spaces as space}
						<SpaceItem
							{space}
							onUpdate={async () => {
								await initSpaces();
							}}
						/>
					{/each}
				</Folder>
			{/if}

			<Folder
				id="chats"
				className="px-2 mt-0.5"
				name={$i18n.t('Chats')}
				markWhole={!$held || ($held.type === 'folder' && $held.from !== null)}
				onAdd={() => {
					showCreateFolderModal = true;
				}}
				onAddLabel={$i18n.t('New Folder')}
				on:change={async (e) => {
					selectedFolder.set(null);
					await goto('/');
				}}
				on:import={(e) => {
					importChatHandler(e.detail);
				}}
				on:drop={async (e) => {
					const { type, id, item } = e.detail;

					if (type === 'chat') {
						let chat = await getChatById(localStorage.token, id).catch((error) => {
							return null;
						});
						if (!chat && item) {
							chat = await importChat(
								localStorage.token,
								item.chat,
								item?.meta ?? {},
								false,
								null,
								item?.created_at ?? null,
								item?.updated_at ?? null
							);
						}

						if (chat) {
							console.log(chat);
							if (chat.folder_id) {
								const res = await updateChatFolderIdById(localStorage.token, chat.id, null).catch(
									(error) => {
										toast.error(`${error}`);
										return null;
									}
								);
							}

							if (chat.pinned) {
								const res = await toggleChatPinnedStatusById(localStorage.token, chat.id);
							}

							initChatList();
						}
					} else if (type === 'folder') {
						if (folders[id].parent_id === null) {
							return;
						}

						const res = await updateFolderParentIdById(localStorage.token, id, null).catch(
							(error) => {
								toast.error(`${error}`);
								return null;
							}
						);

						if (res) {
							await initFolders();
						}
					}
				}}
			>
				<!-- Toggle icon bar: folders, pinned, dates, shared -->
				{#if Object.keys(folders).length > 0 || $pinnedChats.length > 0 || groupedChats.length > 0 || $sharedByMeChats.length > 0 || $sharedWithMeChats.length > 0}
					<div style="--d:flex; --ai:center; --g:0.2rem; --px:0.4rem; --pt:0.2rem; --pb:0.125rem">
						<!-- Section toggles: Pinned, Shared by Me, Shared with Me -->
						{#if $pinnedChats.length > 0}
							<Tooltip content={showPinnedChat ? $i18n.t('Hide Pinned') : $i18n.t('Show Pinned')}>
								<button
									style="--d:flex; --ai:center; --g:0.125rem; --p:0.125rem; --radius:0.2rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --hvr-c:var(--color-gray-600); --hvr-dark-c:var(--color-gray-300); --tn:color 150ms ease"
									on:click={() => {
										showPinnedChat = !showPinnedChat;
										localStorage.setItem('showPinnedChat', String(showPinnedChat));
									}}
								>
									<Icon name="bookmark" className="size-[0.8rem]" strokeWidth="2" />
									{#if showPinnedChat}
										<Icon name="chevron-down" className="size-2.5" strokeWidth="2.5" />
									{:else}
										<Icon name="chevron-right" className="size-2.5" strokeWidth="2.5" />
									{/if}
								</button>
							</Tooltip>
						{/if}

						{#if $sharedByMeChats.length > 0}
							<Tooltip
								content={showSharedByMe
									? $i18n.t('Hide Shared by Me')
									: $i18n.t('Show Shared by Me')}
							>
								<button
									style="--d:flex; --ai:center; --g:0.125rem; --p:0.125rem; --radius:0.2rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --hvr-c:var(--color-gray-600); --hvr-dark-c:var(--color-gray-300); --tn:color 150ms ease"
									on:click={() => {
										showSharedByMe = !showSharedByMe;
										localStorage.setItem('showSharedByMe', String(showSharedByMe));
									}}
								>
									<!-- Share/outgoing arrow icon -->
									<Icon name="share-outline" className="size-[0.8rem]" strokeWidth="2" />
									{#if showSharedByMe}
										<Icon name="chevron-down" className="size-2.5" strokeWidth="2.5" />
									{:else}
										<Icon name="chevron-right" className="size-2.5" strokeWidth="2.5" />
									{/if}
								</button>
							</Tooltip>
						{/if}

						{#if $sharedWithMeChats.length > 0}
							<Tooltip
								content={showSharedWithMe
									? $i18n.t('Hide Shared with Me')
									: $i18n.t('Show Shared with Me')}
							>
								<button
									style="--d:flex; --ai:center; --g:0.125rem; --p:0.125rem; --radius:0.2rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --hvr-c:var(--color-gray-600); --hvr-dark-c:var(--color-gray-300); --tn:color 150ms ease"
									on:click={() => {
										showSharedWithMe = !showSharedWithMe;
										localStorage.setItem('showSharedWithMe', String(showSharedWithMe));
									}}
								>
									<!-- Envelope icon -->
									<Icon name="envelope-outline" className="size-[0.8rem]" strokeWidth="2" />
									{#if showSharedWithMe}
										<Icon name="chevron-down" className="size-2.5" strokeWidth="2.5" />
									{:else}
										<Icon name="chevron-right" className="size-2.5" strokeWidth="2.5" />
									{/if}
								</button>
							</Tooltip>
						{/if}

						<!-- Separator between section toggles and display toggles -->
						{#if ($pinnedChats.length > 0 || $sharedByMeChats.length > 0 || $sharedWithMeChats.length > 0) && (Object.keys(folders).length > 0 || groupedChats.length > 0)}
							<div style="--w:1px; --h:0.6rem; --bgc:var(--color-gray-200); --dark-bgc:var(--color-gray-700); --mx:0.1rem"></div>
						{/if}

						<!-- Display toggles: Folders, Fold Dates -->
						{#if Object.keys(folders).length > 0}
							<Tooltip
								content={showFolders ? $i18n.t('Hide Folders') : $i18n.t('Show Folders')}
							>
								<button
									style="--d:flex; --ai:center; --g:0.125rem; --p:0.125rem; --radius:0.2rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --hvr-c:var(--color-gray-600); --hvr-dark-c:var(--color-gray-300); --tn:color 150ms ease"
									on:click={() => {
										setShowFolders(!showFolders);
									}}
								>
									<Icon name="folder" className="size-[0.8rem]" strokeWidth="2" />
									{#if showFolders}
										<Icon name="chevron-down" className="size-2.5" strokeWidth="2.5" />
									{:else}
										<Icon name="chevron-right" className="size-2.5" strokeWidth="2.5" />
									{/if}
								</button>
							</Tooltip>
						{/if}

						{#if groupedChats.length > 0}
							<Tooltip
								content={allDateGroupsCollapsed ? $i18n.t('Unfold Dates') : $i18n.t('Fold Dates')}
							>
								<button
									style="--d:flex; --ai:center; --g:0.125rem; --p:0.125rem; --radius:0.2rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --hvr-c:var(--color-gray-600); --hvr-dark-c:var(--color-gray-300); --tn:color 150ms ease"
									on:click={() => {
										if (allDateGroupsCollapsed) {
											unfoldAllDateGroups();
										} else {
											foldAllDateGroups();
										}
									}}
								>
									<Icon name="clock-outline" className="size-[0.8rem]" strokeWidth="2" />
									{#if allDateGroupsCollapsed}
										<Icon name="chevron-right" className="size-2.5" strokeWidth="2.5" />
									{:else}
										<Icon name="chevron-down" className="size-2.5" strokeWidth="2.5" />
									{/if}
								</button>
							</Tooltip>
						{/if}
					</div>
				{/if}

				<!-- Pinned chats (toggled via icon bar) -->
				{#if $pinnedChats.length > 0 && showPinnedChat}
					<div style="--pl:0.6rem; --pt:0.4rem; --pb:0.2rem; --size:0.6rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --weight:500; --tt:uppercase; --ls:0.03em">{$i18n.t('Pinned')}</div>
					<!-- svelte-ignore a11y-no-static-element-interactions -->
					<div
						transition:slide={{ duration: 200, easing: quintOut }}
						style="--d:flex; --fd:column; --g:0.2rem; --radius:0.6rem; --pos:relative"
						on:dragover={(e) => offer(e, 'pinned', $held?.type !== 'folder')}
						on:drop|preventDefault|stopPropagation={async (e) => {
							if (e.dataTransfer?.items && e.dataTransfer.items.length > 0) {
								for (const item of Array.from(e.dataTransfer.items)) {
									if (item.kind === 'file') {
										const file = item.getAsFile();
										if (file && file.type === 'application/json') {
											const reader = new FileReader();
											reader.onload = async (event) => {
												try {
													const fileContent = JSON.parse(event.target.result);
													importChatHandler(fileContent, true);
												} catch (error) {
													console.error('Error parsing JSON file:', error);
												}
											};
											reader.readAsText(file);
										}
									} else {
										try {
											const dataTransfer = e.dataTransfer.getData('text/plain');
											if (dataTransfer) {
												const data = JSON.parse(dataTransfer);
												if (data.type === 'chat') {
													let chat = await getChatById(localStorage.token, data.id).catch(
														() => null
													);
													if (!chat && data.item) {
														chat = await importChat(
															localStorage.token,
															data.item.chat,
															data.item?.meta ?? {},
															false,
															null,
															data.item?.created_at ?? null,
															data.item?.updated_at ?? null
														);
													}
													if (chat) {
														if (chat.folder_id) {
															await updateChatFolderIdById(localStorage.token, chat.id, null).catch(
																(error) => {
																	toast.error(`${error}`);
																}
															);
														}
														if (!chat.pinned) {
															await toggleChatPinnedStatusById(localStorage.token, chat.id);
														}
														initChatList();
													}
												}
											}
										} catch {
											// Not valid JSON drop data
										}
									}
								}
							}
						}}
					>
						{#if $over === 'pinned'}
							<div
								style="--pos:absolute; --top:0; --left:0; --w:100%; --h:100%; --z:50; --pe:none; {MARK}"
							></div>
						{/if}
						<div
							style="--ml:0.6rem; --pl:0.2rem; --mt:1px; --d:flex; --fd:column; --ofy:auto; --bc:var(--color-gray-100); --dark-bc:var(--color-gray-900)"
							class="scrollbar-hidden border-s"
						>
							{#each $pinnedChats as chat, idx (`pinned-chat-${chat?.id ?? idx}`)}
								<ChatItem
									className=""
									id={chat.id}
									title={chat.title}
									folderId={chat.folder_id}
									{shiftKey}
									selected={selectedChatId === chat.id}
									on:select={() => {
										selectedChatId = chat.id;
									}}
									on:unselect={() => {
										selectedChatId = null;
									}}
									on:change={async () => {
										initChatList();
									}}
									on:tag={(e) => {
										const { type, name } = e.detail;
										tagEventHandler(type, name, chat.id);
									}}
								/>
							{/each}
						</div>
					</div>
				{/if}

				<!-- Shared by me (toggled via icon bar) -->
				{#if $sharedByMeChats.length > 0 && showSharedByMe}
					<div style="--pl:0.6rem; --pt:0.4rem; --pb:0.2rem; --size:0.6rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --weight:500; --tt:uppercase; --ls:0.03em">{$i18n.t('Shared by Me')}</div>
					<div transition:slide={{ duration: 200, easing: quintOut }} style="--d:flex; --fd:column">
						<div
							style="--ml:0.6rem; --pl:0.2rem; --mt:1px; --d:flex; --fd:column; --ofy:auto; --bc:var(--color-gray-100); --dark-bc:var(--color-gray-900)"
							class="scrollbar-hidden border-s"
						>
							<SharedByMeList items={$sharedByMeChats} />
						</div>
					</div>
				{/if}

				<!-- Shared with me (toggled via icon bar) -->
				{#if $sharedWithMeChats.length > 0 && showSharedWithMe}
					<div style="--pl:0.6rem; --pt:0.4rem; --pb:0.2rem; --size:0.6rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --weight:500; --tt:uppercase; --ls:0.03em">{$i18n.t('Shared with Me')}</div>
					<div transition:slide={{ duration: 200, easing: quintOut }} style="--d:flex; --fd:column">
						<div
							style="--ml:0.6rem; --pl:0.2rem; --mt:1px; --d:flex; --fd:column; --ofy:auto; --bc:var(--color-gray-100); --dark-bc:var(--color-gray-900)"
							class="scrollbar-hidden border-s"
						>
							<SharedWithMeList items={$sharedWithMeChats} />
						</div>
					</div>
				{/if}

				<!-- Something held needs its places: a folded list opens until it is dropped. -->
				{#if (showFolders || $held) && Object.keys(folders).length > 0}
					<div style="--pl:0.6rem; --pt:0.4rem; --pb:0.2rem; --size:0.6rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --weight:500; --tt:uppercase; --ls:0.03em">{$i18n.t('Folders')}</div>
					<Folders
						{folders}
						{shiftKey}
						onDelete={(folderId) => {
							selectedFolder.set(null);
							initChatList();
						}}
						on:update={() => {
							initChatList();
						}}
						on:import={(e) => {
							const { folderId, items } = e.detail;
							importChatHandler(items, false, folderId);
						}}
						on:change={async () => {
							initChatList();
						}}
					/>
				{/if}

				{#if $held?.type === 'chat' && $held.from}
					<div
						data-cy="take-out"
						data-drop={$over === 'chats' ? 'over' : 'place'}
						style="--pos:sticky; --top:0; --z:20; --my:0.4rem; --mx:0.4rem; --p:0.5rem; --ta:center; --size:0.7rem; --weight:500; --c:var(--color-gray-700); --bgc:var(--color-gray-50); {$over ===
						'chats'
							? MARK
							: PLACE}"
					>
						{$i18n.t('Take out of folder')}
					</div>
				{/if}

				{#if !allDateGroupsCollapsed}
				{#if groupedChats.length > 0}
					<div style="--pl:0.6rem; --pt:0.4rem; --pb:0.2rem; --size:0.6rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-500); --weight:500; --tt:uppercase; --ls:0.03em">{$i18n.t('Recent')}</div>
				{/if}

				<div style="--fx:1 1 0%; --d:flex; --fd:column; --ofy:auto" class="scrollbar-hidden">
					<div style="--pt:0.4rem; --radius:0.8rem; --m:0">
						{#if $chats}
							{#each groupedChats as group, groupIdx (`date-group-${group.timeRange}`)}
								<!-- Date group header -->
								<!-- svelte-ignore a11y-click-events-have-key-events -->
								<!-- svelte-ignore a11y-no-static-element-interactions -->
								<div
									style="--w:100%; --pl:0.4rem; --pr:0.625rem; --size:0.6rem; --c:var(--color-gray-500); --dark-c:var(--color-gray-500); --weight:500; --pb:0.4rem; --d:flex; --ai:center; --g:0.2rem; --cur:pointer; --radius:0.2rem; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:background-color 150ms ease"
									class={groupIdx === 0 ? '' : 'pt-5'}
									on:click={() => toggleDateGroup(group.timeRange)}
								>
									<div style="--c:var(--color-gray-300); --dark-c:var(--color-gray-600); --fs:0">
										{#if collapsedDateGroups[group.timeRange]}
											<Icon name="chevron-right" className="size-3" strokeWidth="2.5" />
										{:else}
											<Icon name="chevron-down" className="size-3" strokeWidth="2.5" />
										{/if}
									</div>
									<div style="--fx:1 1 0%">
										{$i18n.t(group.timeRange)}
									</div>
									{#if collapsedDateGroups[group.timeRange]}
										<div
											style="--size:0.625rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-600)"
										>
											({group.chats.length})
										</div>
									{/if}
								</div>
								<!-- localisation keys for time_range to be recognized from the i18next parser (so they don't get automatically removed):
								{$i18n.t('Today')}
								{$i18n.t('Yesterday')}
								{$i18n.t('Previous 7 days')}
								{$i18n.t('Previous 30 days')}
								{$i18n.t('January')}
								{$i18n.t('February')}
								{$i18n.t('March')}
								{$i18n.t('April')}
								{$i18n.t('May')}
								{$i18n.t('June')}
								{$i18n.t('July')}
								{$i18n.t('August')}
								{$i18n.t('September')}
								{$i18n.t('October')}
								{$i18n.t('November')}
								{$i18n.t('December')}
								-->

								<!-- Chat items with slide transition -->
								{#if !collapsedDateGroups[group.timeRange]}
									<div transition:slide={{ duration: 200, easing: quintOut }}>
										{#each group.chats as chat (`chat-${chat.id}`)}
											<ChatItem
												className=""
												id={chat.id}
												title={chat.title}
												folderId={chat.folder_id}
												folderName={folders[chat.folder_id]?.name}
												{shiftKey}
												selected={selectedChatId === chat.id}
												on:select={() => {
													selectedChatId = chat.id;
												}}
												on:unselect={() => {
													selectedChatId = null;
												}}
												on:change={async () => {
													initChatList();
												}}
												on:tag={(e) => {
													const { type, name } = e.detail;
													tagEventHandler(type, name, chat.id);
												}}
											/>
										{/each}
									</div>
								{/if}
							{/each}

							{#if $scrollPaginationEnabled && !allChatsLoaded}
								<Loader
									on:visible={(e) => {
										if (!chatListLoading) {
											loadMoreChats();
										}
									}}
								>
									<div
										style="--w:100%; --d:flex; --jc:center; --py:0.2rem; --size:0.6rem; animation:pulse 2s cubic-bezier(0.4, 0, 0.6, 1) infinite; --ai:center; --g:0.5rem"
									>
										<Spinner className=" size-4" />
										<div class=" ">Loading...</div>
									</div>
								</Loader>
							{/if}
						{:else}
							<div
								style="--w:100%; --d:flex; --jc:center;
									--py:0.2rem; --size:0.6rem;
									animation:pulse 2s cubic-bezier(0.4, 0, 0.6, 1) infinite;
									--ai:center; --g:0.5rem"
							>
								<Spinner className=" size-4" />
								<div class=" ">Loading...</div>
							</div>
						{/if}
					</div>
				</div>
				{/if}
			</Folder>
		</div>

		<div style="--px:0.5rem">
			<div style="--d:flex; --fd:column" class="font-primary">
				{#if $user !== undefined && $user !== null}
					<UserMenu
						role={$user?.role}
						on:show={(e) => {
							if (e.detail === 'archived-chat') {
								showArchivedChats.set(true);
							}
						}}
					>
						<button
							style="--radius: 1em; --w:100%; --p:0.2rem; --d:flex; --ai:center; --g:0.5rem; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1)"
						>
							<div style="--as:center; --mr:0.6rem">
								<img
									src={$user?.profile_image_url}
									style="--maxw:30px; --objf:cover; --radius:9999px"
									alt="User profile"
								/>
							</div>
							<div style="--as:center; --weight:500">{$user?.name}</div>
						</button>
					</UserMenu>
				{/if}
			</div>
		</div>
	</div>
</div>

<style>
	.scrollbar-hidden:active::-webkit-scrollbar-thumb,
	.scrollbar-hidden:focus::-webkit-scrollbar-thumb,
	.scrollbar-hidden:hover::-webkit-scrollbar-thumb {
		visibility: visible;
	}
	.scrollbar-hidden::-webkit-scrollbar-thumb {
		visibility: hidden;
	}
</style>
