<script lang="ts">
	// Deleting a folder: asks what happens to its chats, does it, and says what was done.
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { deleteFolderById, getFolderContents } from '$lib/apis/folders';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';

	const i18n: any = getContext('i18n');

	export let folder: { id: string; name: string };
	export let onDeleted: () => void = () => {};

	let show = false;
	let inside = { chats: 0, archived_chats: 0, folders: 0, can_delete_chats: false };

	// The folders inside always go too, so the words name them. Each is a whole string.
	$: words = inside.folders
		? {
				folder: $i18n.t('Delete folders'),
				keep: $i18n.t('Delete folders only'),
				both: $i18n.t('Delete folders and chats'),
				folderDone: $i18n.t('Folders deleted.'),
				keepDone: $i18n.t('Folders deleted. Chats kept.'),
				bothDone: $i18n.t('Folders and chats deleted.')
			}
		: {
				folder: $i18n.t('Delete folder'),
				keep: $i18n.t('Delete folder only'),
				both: $i18n.t('Delete folder and chats'),
				folderDone: $i18n.t('Folder deleted.'),
				keepDone: $i18n.t('Folder deleted. Chats kept.'),
				bothDone: $i18n.t('Folder and chats deleted.')
			};

	const failed = () => {
		toast.error($i18n.t('Nothing was deleted. Try again.'));
		return null;
	};

	export const ask = async () => {
		const counted = await getFolderContents(localStorage.token, folder.id).catch(failed);
		if (counted) {
			inside = counted;
			show = true;
		}
	};

	const remove = async (chats: 'keep' | 'delete', done: string) => {
		show = false;
		if (await deleteFolderById(localStorage.token, folder.id, chats).catch(failed)) {
			toast.success(done);
			onDeleted();
		}
	};

	const button =
		'--w:100%; --jc:center; --ta:center; --py:0.625rem; --px:1rem; --radius:0.5rem; --weight:500; --size:0.9rem; --cur:pointer; --oe-focus:2px solid var(--blue); outline-offset:2px';
</script>

<ConfirmDialog bind:show title={$i18n.t('Delete folder “{{NAME}}”?', { NAME: folder.name })}>
	<div data-cy="folder-delete-inside" style="--size:0.9rem; --c:var(--text-main); --lh:1.6">
		{#if inside.archived_chats}
			<div>
				{$i18n.t('Chats inside: {{COUNT}} ({{ARCHIVED}} archived)', {
					COUNT: inside.chats,
					ARCHIVED: inside.archived_chats
				})}
			</div>
		{:else if inside.chats}
			<div>{$i18n.t('Chats inside: {{COUNT}}', { COUNT: inside.chats })}</div>
		{/if}
		{#if inside.folders}
			<div>{$i18n.t('Folders inside: {{COUNT}}', { COUNT: inside.folders })}</div>
		{/if}
	</div>

	<div slot="actions" style="--mt:1.25rem; --d:flex; --fd:column; --g:0.6rem">
		<button
			type="button"
			data-first-focus
			data-cy="folder-delete-keep"
			style="{button}; --bgc:var(--text-main); --c:var(--background)"
			on:click={() => remove('keep', inside.chats ? words.keepDone : words.folderDone)}
		>
			{inside.chats ? words.keep : words.folder}
		</button>
		{#if inside.chats && inside.can_delete_chats}
			<div>
				<button
					type="button"
					data-cy="folder-delete-both"
					aria-describedby="folder-delete-warning"
					style="{button}; --bgc:transparent; --b:1px solid var(--border); --c:color-mix(in srgb, var(--red) 75%, var(--text-main))"
					on:click={() => remove('delete', words.bothDone)}
				>
					{words.both}
				</button>
				<div
					id="folder-delete-warning"
					style="--mt:0.3rem; --ta:center; --size:0.75rem; --c:var(--text-main)"
				>
					{$i18n.t("Chats can't be recovered.")}
				</div>
			</div>
		{/if}
		<button
			type="button"
			data-cy="folder-delete-cancel"
			style="{button}; --bgc:transparent; --c:var(--text-main)"
			on:click={() => (show = false)}
		>
			{$i18n.t('Cancel')}
		</button>
	</div>
</ConfirmDialog>
