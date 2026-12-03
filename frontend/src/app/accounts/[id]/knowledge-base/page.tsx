"use client";

import Link from "next/link";
import { use, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, BookOpen, Search, Trash2 } from "lucide-react";
import { apiErrorMessage, clearKnowledgeBase, deleteKnowledgeEntry, getAccount, getKnowledgeBase } from "@/lib/api";
import { formatDate, siteName, timeAgo } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/form";
import { useConfirm } from "@/components/ui/overlay";
import { EmptyState, Notice, PageHeader, Skeleton } from "@/components/ui/primitives";

const sources: Record<string, string> = { profile: "Profile", attention: "Attention check" };
const sourceLabel = (source: string) => sources[source] ?? (source.startsWith("llm_") ? "AI model" : source.replaceAll("_", " "));

export default function KnowledgeBasePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [search, setSearch] = useState("");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const account = useQuery({ queryKey: ["account", id], queryFn: () => getAccount(id) });
  const entries = useQuery({
    queryKey: ["knowledge-base", id, search], queryFn: () => getKnowledgeBase(id, search), enabled: !!account.data,
    staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["knowledge-base", id] });
  const remove = useMutation({ mutationFn: (entryId: string) => deleteKnowledgeEntry(id, entryId), onSuccess: refresh });
  const clear = useMutation({
    mutationFn: async () => {
      const ok = await confirm({
        title: `Clear all ${entries.data?.length ?? 0} saved answers?`, confirmLabel: "Clear knowledge base", tone: "danger",
        description: "The agent will work these answers out again. The account, its run history and survey progress are kept.",
      });
      return ok ? clearKnowledgeBase(id) : 0;
    },
    onSuccess: refresh,
  });
  const name = account.data ? `${siteName(account.data.url)} · ${account.data.adapter?.email ?? ""}` : "this account";
  const count = entries.data?.length ?? 0;

  return (
    <div className="page">
      <PageHeader
        leading={<Button asChild variant="ghost" size="icon" aria-label="Back to accounts"><Link href="/accounts"><ArrowLeft className="h-4 w-4" /></Link></Button>}
        title="Knowledge base" subtitle={`Answers the agent verified on the site and reuses for ${name}.`}
        actions={<>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-muted-foreground" />
            <Input aria-label="Search knowledge base" placeholder="Search questions" value={search} onChange={(event) => setSearch(event.target.value)} className="w-64 pl-8" />
          </div>
          <Button variant="secondary" disabled={clear.isPending || !count} onClick={() => clear.mutate()}><Trash2 className="h-3.5 w-3.5" />Clear all</Button>
        </>} />
      <div className="min-h-0 flex-1 overflow-auto">
        {(account.isError || entries.isError) && (
          <div className="p-6">
            <Notice tone="danger" icon={AlertTriangle} action={<Button variant="secondary" size="sm" onClick={() => { void account.refetch(); void entries.refetch(); }}>Try again</Button>}>
              The knowledge base could not be loaded. {apiErrorMessage(account.error ?? entries.error)}
            </Notice>
          </div>
        )}
        {(clear.isError || remove.isError) && <div className="px-6 pt-4"><Notice tone="danger" icon={AlertTriangle}>The change was not saved. Refresh and try again.</Notice></div>}
        {account.isLoading || entries.isLoading ? (
          <div className="space-y-2 p-6">{Array.from({ length: 6 }).map((_, index) => <Skeleton key={index} className="h-10" />)}</div>
        ) : count === 0 && !entries.isError && !account.isError ? (
          <EmptyState icon={BookOpen} title={search ? "No saved answer matches" : "No saved answers yet"}
            description={search ? "Try a different word from the question." : "Each answer is saved here as soon as the survey site accepts it, so later surveys reuse it instead of asking the model again."} />
        ) : count > 0 ? (
          <table className="data-table">
            <thead><tr><th>Question</th><th>Answer</th><th>Source</th><th className="text-right">Used</th><th>Last used</th><th /></tr></thead>
            <tbody>
              {entries.data?.map((entry) => (
                <tr key={entry.id}>
                  <td className="max-w-[460px] py-2">
                    <p className="line-clamp-2 text-foreground" title={entry.question_text}>{entry.question_text}</p>
                    {entry.context_text && entry.context_text !== entry.question_text && <p className="mt-0.5 line-clamp-1 text-2xs text-muted-foreground" title={entry.context_text}>{entry.context_text}</p>}
                  </td>
                  <td className="max-w-[260px] py-2 font-mono text-xs text-primary"><span className="line-clamp-2 break-words">{Array.isArray(entry.answer) ? entry.answer.join(", ") : String(entry.answer)}</span></td>
                  <td className="whitespace-nowrap text-xs text-muted-foreground">{sourceLabel(entry.answer_source)}</td>
                  <td className="text-right font-mono text-xs tabular">{entry.usage_count}</td>
                  <td className="whitespace-nowrap text-xs text-muted-foreground" title={formatDate(entry.last_used_at, "MMM d, yyyy · HH:mm")}>{timeAgo(entry.last_used_at)}</td>
                  <td className="w-[1%]"><Button variant="ghost" size="icon-sm" aria-label="Delete saved answer" title="Delete saved answer" disabled={remove.isPending} onClick={() => remove.mutate(entry.id)}><Trash2 className="h-3.5 w-3.5" /></Button></td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </div>
      <div className="flex h-9 shrink-0 items-center border-t bg-panel px-6 text-xs text-muted-foreground">{count}{count === 500 ? "+" : ""} saved answer{count === 1 ? "" : "s"}</div>
    </div>
  );
}
