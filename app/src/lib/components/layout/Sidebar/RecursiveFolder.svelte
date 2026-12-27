<script>
	import { getContext, createEventDispatcher, onMount, tick } from 'svelte';
	import Icon from '$lib/components/Icon.svelte';

	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	import fileSaver from 'file-saver';
	const { saveAs } = fileSaver;

	import { toast } from 'svelte-sonner';

	import { chatId, selectedFolder } from '$lib/stores';

	import {
		updateFolderIsExpandedById,
		updateFolderById,
		updateFolderParentIdById
	} from '$lib/apis/folders';
	import {
		getChatById,
		getChatsByFolderId,
		importChat,
		updateChatFolderIdById
	} from '$lib/apis/chats';

	import Collapsible from '../../common/Collapsible.svelte';
	import { held, MARK, offer, over, pickUp, PLACE, takes } from '$lib/utils/dragging';


	import ChatItem from './ChatItem.svelte';
	import FolderMenu from './Folders/FolderMenu.svelte';
	import DeleteFolderDialog from './Folders/DeleteFolderDialog.svelte';
	import FolderModal from './Folders/FolderModal.svelte';
	import { goto } from '$app/navigation';

	export let open = false;

	export let folders;
	export let folderId;
	export let shiftKey = false;

	export let className = '';

	export let onDelete = (e) => {};

	let folderElement;

	let showFolderModal = false;
	/** @type {DeleteFolderDialog} */
	let deleteDialog;
	let edit = false;

	// A file or a chat from another window is not held here, and every folder takes those.
	$: canTake = !$held || takes($held, folderId, folders);
	$: isOver = $over === folderId;

	let name = '';
	let isFolderHovered = false;

	const onDrop = async (e) => {
		e.preventDefault();
		e.stopPropagation();

		if (folderElement.contains(e.target)) {
			console.log('Dropped on the Button');

			if (e.dataTransfer.items && e.dataTransfer.items.length > 0) {
				// Iterate over all items in the DataTransferItemList use functional programming
				for (const item of Array.from(e.dataTransfer.items)) {
					// If dropped items aren't files, reject them
					if (item.kind === 'file') {
						const file = item.getAsFile();
						if (file && file.type === 'application/json') {
							console.log('Dropped file is a JSON file!');

							// Read the JSON file with FileReader
							const reader = new FileReader();
							reader.onload = async function (event) {
								try {
									const fileContent = JSON.parse(event.target.result);
									open = true;
									dispatch('import', {
										folderId: folderId,
										items: fileContent
									});
								} catch (error) {
									console.error('Error parsing JSON file:', error);
								}
							};

							// Start reading the file
							reader.readAsText(file);
						} else {
							console.error('Only JSON file types are supported.');
						}

						console.log(file);
					} else {
						// Handle the drag-and-drop data for folders or chats (same as before)
						const dataTransfer = e.dataTransfer.getData('text/plain');
						const data = JSON.parse(dataTransfer);
						console.log(data);

						const { type, id, item } = data;

						if (type === 'folder') {
							open = true;
							if (id === folderId) {
								return;
							}
							// Move the folder
							const res = await updateFolderParentIdById(localStorage.token, id, folderId).catch(
								(error) => {
									toast.error(`${error}`);
									return null;
								}
							);

							if (res) {
								dispatch('update');
							}
						} else if (type === 'chat') {
							open = true;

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
								).catch((error) => {
									toast.error(`${error}`);
									return null;
								});
							}

							// Move the chat
							const res = await updateChatFolderIdById(localStorage.token, chat.id, folderId).catch(
								(error) => {
									toast.error(`${error}`);
									return null;
								}
							);

							if (res) {
								dispatch('update');
							}
						}
					}
				}
			}
		}
	};

	onMount(async () => {
		open = folders[folderId].is_expanded;
		if (folders[folderId]?.new) {
			delete folders[folderId].new;

			await tick();
			renameHandler();
		}
	});

	const updateHandler = async ({ name, data }) => {
		if (name === '') {
			toast.error($i18n.t('Folder name cannot be empty.'));
			return;
		}

		const currentName = folders[folderId].name;

		name = name.trim();
		folders[folderId].name = name;

		const res = await updateFolderById(localStorage.token, folderId, {
			name,
			...(data ? { data } : {})
		}).catch((error) => {
			toast.error(`${error}`);

			folders[folderId].name = currentName;
			return null;
		});

		if (res) {
			folders[folderId].name = name;
			if (data) {
				folders[folderId].data = data;
			}

			// toast.success($i18n.t('Folder name updated successfully'));
			toast.success($i18n.t('Folder updated successfully'));

			if ($selectedFolder?.id === folderId) {
				selectedFolder.set(folders[folderId]);
			}

			dispatch('update');
		}
	};

	const isExpandedUpdateHandler = async () => {
		folders[folderId].is_expanded = open; // so it is the same after the list was hidden and shown again
		const res = await updateFolderIsExpandedById(localStorage.token, folderId, open).catch(
			(error) => {
				toast.error(`${error}`);
				return null;
			}
		);
	};

	let isExpandedUpdateTimeout;

	const isExpandedUpdateDebounceHandler = (open) => {
		clearTimeout(isExpandedUpdateTimeout);
		isExpandedUpdateTimeout = setTimeout(() => {
			isExpandedUpdateHandler();
		}, 500);
	};

	$: isExpandedUpdateDebounceHandler(open);

	const renameHandler = async () => {
		console.log('Edit');
		await tick();
		name = folders[folderId].name;

		edit = true;
		await tick();

		const input = document.getElementById(`folder-${folderId}-input`);

		if (input) {
			input.focus();
		}
	};

	const exportHandler = async () => {
		const chats = await getChatsByFolderId(localStorage.token, folderId).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (!chats) {
			return;
		}

		const blob = new Blob([JSON.stringify(chats)], {
			type: 'application/json'
		});

		saveAs(blob, `folder-${folders[folderId].name}-export-${Date.now()}.json`);
	};
</script>

<DeleteFolderDialog bind:this={deleteDialog} folder={folders[folderId]} onDeleted={() => onDelete(folderId)} />

<FolderModal
	bind:show={showFolderModal}
	edit={true}
	folder={folders[folderId]}
	onSubmit={updateHandler}
/>

<!-- svelte-ignore a11y-no-static-element-interactions -->
<div
	bind:this={folderElement}
	style="--pos:relative; --op:{$held?.id === folderId ? 0.4 : 1}"
	class={className}
	draggable="true"
	data-drop={isOver ? 'over' : $held && canTake ? 'place' : undefined}
	on:dragstart={(e) =>
		pickUp(e, {
			type: 'folder',
			id: folderId,
			title: folders[folderId].name,
			from: folders[folderId].parent_id ?? null
		})}
	on:dragover={(e) => offer(e, folderId, canTake)}
	on:drop={onDrop}
>
	{#if isOver}
		<div
			style="--pos:absolute; --top:0; --left:0; --w:100%; --h:100%; --z:50; --pe:none; {MARK}"
		></div>
	{/if}

	<Collapsible
		bind:open
		className="w-full"
		buttonClassName="w-full"
		hide={(folders[folderId]?.childrenIds ?? []).length === 0 &&
			(folders[folderId].items?.chats ?? []).length === 0}
		onChange={(state) => {
			dispatch('open', state);
		}}
	>
		<!-- svelte-ignore a11y-no-static-element-interactions -->
		<div style="--w:100%; --m:0" class="group">
			<button
				id="folder-{folderId}-button"
				style="--pos:relative; --w:100%; --py:0.4rem; --px:0.5rem; --radius:0.4rem; --d:flex; --ai:center; --g:0.4rem; --size:0.6rem; --c:var(--color-gray-500); --dark-c:var(--color-gray-500); --weight:500; --hvr-bgc:var(--color-gray-100); --hvr-dark-bgc:var(--color-gray-900); --tn:color, background-color, border-color, text-decoration-color, fill, stroke, opacity, box-shadow, transform, filter, backdrop-filter 150ms cubic-bezier(0.4, 0, 0.2, 1); {$held && canTake && !isOver ? PLACE : ''}"
				class={$selectedFolder?.id === folderId ? 'bg-gray-100 dark:bg-gray-900' : ''}
				on:mouseenter={() => {
					isFolderHovered = true;
				}}
				on:mouseleave={() => {
					isFolderHovered = false;
				}}
				on:dblclick={() => {
					renameHandler();
				}}
				on:click={async (e) => {
					await goto('/');

					selectedFolder.set(folders[folderId]);
				}}
			>
				<div style="--c:var(--color-gray-300); --dark-c:var(--color-gray-600)">
					{#if open}
						<Icon name="chevron-down" className=" size-3" strokeWidth="2.5" />
					{:else}
						<Icon name="chevron-right" className=" size-3" strokeWidth="2.5" />
					{/if}
				</div>

				<div style="--translatey:0.5px; --fx:1 1 0%; --jc:flex-start; --ta:start; --line-clamp:1">
					{#if edit}
						<input
							id="folder-{folderId}-input"
							type="text"
							bind:value={name}
							on:focus={(e) => {
								e.target.select();
							}}
							on:blur={() => {
								updateHandler({ name });
								edit = false;
							}}
							on:click={(e) => {
								// Prevent accidental collapse toggling when clicking inside input
								e.stopPropagation();
							}}
							on:mousedown={(e) => {
								// Prevent accidental collapse toggling when clicking inside input
								e.stopPropagation();
							}}
							on:keydown={(e) => {
								if (e.key === 'Enter') {
									updateHandler({ name });
									edit = false;
								}
							}}
							style="--w:100%; --h:100%; --bgc:transparent; --c:var(--color-gray-500); --dark-c:var(--color-gray-500); --oe:none"
						/>
					{:else}
						{folders[folderId].name}
					{/if}
				</div>

				{#if !open && (folders[folderId]?.childrenIds ?? []).length + (folders[folderId]?.items?.chats ?? []).length > 0}
					<div
						style="--size:0.625rem; --c:var(--color-gray-400); --dark-c:var(--color-gray-600); --fs:0"
					>
						({(folders[folderId]?.childrenIds ?? []).length +
							(folders[folderId]?.items?.chats ?? []).length})
					</div>
				{/if}

				<button
					style="--pos:absolute;
						--z:10;
						--right:0.5rem;
						--v:{isFolderHovered ? 'visible' : 'hidden'};
						--as:center;
						--d:flex;
						--ai:center;
						--dark-c:var(--color-gray-300)"
					on:pointerup={(e) => {
						e.stopPropagation();
					}}
					on:click={(e) => e.stopPropagation()}
				>
					<FolderMenu
						onEdit={() => {
							showFolderModal = true;
						}}
						onDelete={() => {
							deleteDialog.ask();
						}}
						onExport={() => {
							exportHandler();
						}}
					>
						<button
							style="--p:0.125rem; --hvr-dark-bgc:var(--color-gray-850); --radius:0.5rem; touch-action:auto"
							on:click={(e) => {}}
						>
							<Icon name="ellipsis-horizontal" className="size-4" strokeWidth="2.5" />
						</button>
					</FolderMenu>
				</button>
			</button>
		</div>

		<div slot="content" style="--w:100%">
			{#if (folders[folderId]?.childrenIds ?? []).length > 0 || (folders[folderId].items?.chats ?? []).length > 0}
				<div
					style="--ml:0.6rem; --pl:0.2rem; --mt:1px; --d:flex; --fd:column; --ofy:auto; --bc:var(--color-gray-100); --dark-bc:var(--color-gray-900)"
					class="scrollbar-hidden border-s"
				>
					{#if folders[folderId]?.childrenIds}
						{@const children = folders[folderId]?.childrenIds
							.map((id) => folders[id])
							.sort((a, b) =>
								a.name.localeCompare(b.name, undefined, {
									numeric: true,
									sensitivity: 'base'
								})
							)}

						{#each children as childFolder (`${folderId}-${childFolder.id}`)}
							<svelte:self
								{folders}
								folderId={childFolder.id}
								{shiftKey}
								{onDelete}
								on:import={(e) => {
									dispatch('import', e.detail);
								}}
								on:update={(e) => {
									dispatch('update', e.detail);
								}}
								on:change={(e) => {
									dispatch('change', e.detail);
								}}
							/>
						{/each}
					{/if}

					{#if folders[folderId].items?.chats}
						{#each folders[folderId].items.chats as chat (chat.id)}
							<ChatItem
								id={chat.id}
								title={chat.title}
								{folderId}
								{shiftKey}
								on:change={(e) => {
									dispatch('change', e.detail);
								}}
							/>
						{/each}
					{/if}
				</div>
			{/if}
		</div>
	</Collapsible>
</div>
