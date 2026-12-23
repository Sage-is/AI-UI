<script lang="ts">
	// Files on their way into this knowledge base. The server does the work and keeps
	// the list, so a reader can leave and come back; this only watches it.
	import { createEventDispatcher, getContext, onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		getIndexingFiles,
		removeFileFromKnowledgeById,
		retryIndexingFile,
		type IndexingFile
	} from '$lib/apis/knowledge';

	const i18n = getContext<any>('i18n');
	const dispatch = createEventDispatcher();

	export let id: string;

	export let files: IndexingFile[] = [];
	let timer: ReturnType<typeof setTimeout>;
	let gone = false;
	let removed = new Set<string>();

	/** Look now, and again every two seconds while something is being indexed. */
	export async function refresh() {
		clearTimeout(timer);
		const now = await getIndexingFiles(localStorage.token, id).catch(() => null);
		if (gone) return;
		if (now) {
			const left = new Set(now.map((file) => file.id));
			const added = files.filter((file) => !left.has(file.id) && !removed.has(file.id));
			files = now;
			if (added.length) dispatch('added', added);
		}
		clearTimeout(timer);
		if (!now || now.some((file) => file.state === 'indexing')) {
			timer = setTimeout(refresh, now ? 2000 : 10000);
		}
	}

	/** Follow a file just uploaded: a small one may be done before the first look. */
	export function watch(file: IndexingFile) {
		files = [...files.filter((other) => other.id !== file.id), file];
		return refresh();
	}

	const run = async (action: Promise<unknown>) => {
		await action.catch((e) => toast.error(`${e}`));
		await refresh();
	};

	const remove = (fileId: string) => {
		removed.add(fileId);
		run(removeFileFromKnowledgeById(localStorage.token, id, fileId));
	};

	const words = (file: IndexingFile) => {
		if (file.state === 'failed') return `${$i18n.t('Not added')}: ${file.error}`;
		if (file.state === 'interrupted') return $i18n.t('Stopped before it finished.');
		if (!file.total) return $i18n.t('Reading the file');
		return $i18n.t('Indexing {{done}} of {{total}}', { done: file.done, total: file.total });
	};

	onMount(refresh);
	onDestroy(() => {
		gone = true;
		clearTimeout(timer);
	});
</script>

{#if files.length}
	<ul data-cy="indexing-files" style="--m:0.4rem 0 0; --p:0 0.6rem; --lis:none; --size:0.75rem">
		{#each files as file (file.id)}
			<li data-cy="indexing-file" data-state={file.state} style="--p:0.4rem 0">
				<div style="--weight:500; --line-clamp:1">{file.name}</div>
				<div
					role={file.state === 'indexing' ? undefined : 'alert'}
					style="--c:var(--color-gray-500); --wb:break-word"
				>
					{words(file)}
				</div>
				{#if file.state === 'indexing'}
					{#if file.total}
						<progress
							aria-label={file.name}
							max={file.total}
							value={file.done}
							style="--w:100%; --h:0.35rem; accent-color:currentColor"
						></progress>
					{:else}
						<!-- No `value` at all: Svelte sets an undefined one, and that throws. -->
						<progress aria-label={file.name} style="--w:100%; --h:0.35rem; accent-color:currentColor"></progress>
					{/if}
				{:else}
					<div style="--d:flex; --g:0.75rem; --mt:0.2rem">
						<button
							type="button"
							style="--td:underline; --cur:pointer"
							on:click={() => run(retryIndexingFile(localStorage.token, id, file.id))}
							>{$i18n.t('Try again')}</button
						>
						<button
							type="button"
							style="--td:underline; --cur:pointer"
							on:click={() => remove(file.id)}>{$i18n.t('Remove')}</button
						>
					</div>
				{/if}
			</li>
		{/each}
	</ul>
{/if}
