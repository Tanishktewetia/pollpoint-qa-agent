"use client";

import Link from "next/link";
import { use } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { apiErrorMessage, getAccount } from "@/lib/api";
import { AccountForm } from "@/components/account-form";
import { Button } from "@/components/ui/button";
import { Notice, PageHeader, Skeleton } from "@/components/ui/primitives";

export default function EditAccountPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const query = useQuery({ queryKey: ["account", id], queryFn: () => getAccount(id), refetchOnWindowFocus: false });
  if (query.isLoading) {
    return (
      <div className="page" role="status" aria-label="Loading account">
        <PageHeader title="Edit account" />
        <div className="page-body space-y-3"><Skeleton className="h-10 w-1/2" /><Skeleton className="h-40" /><Skeleton className="h-40" /></div>
      </div>
    );
  }
  if (query.isError || !query.data) {
    return (
      <div className="page">
        <PageHeader title="Edit account" />
        <div className="page-body">
          <Notice tone="danger" icon={AlertTriangle} action={<Button variant="secondary" size="sm" onClick={() => query.refetch()}>Try again</Button>}>{apiErrorMessage(query.error)}</Notice>
          <Button asChild variant="link" className="mt-3 px-0"><Link href="/accounts">Back to accounts</Link></Button>
        </div>
      </div>
    );
  }
  return <AccountForm key={query.data.id} account={query.data} />;
}
