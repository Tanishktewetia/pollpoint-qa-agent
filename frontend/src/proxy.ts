import { NextRequest, NextResponse } from "next/server";
import { dashboardAuth } from "@/lib/server/dashboard-auth";

export async function proxy(request: NextRequest) {
  return (await dashboardAuth(request)) ?? NextResponse.next();
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
