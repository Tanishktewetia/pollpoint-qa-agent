import { proxyBackend } from "@/lib/server/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
async function handle(request: Request, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  return proxyBackend(request, path);
}
export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE };
