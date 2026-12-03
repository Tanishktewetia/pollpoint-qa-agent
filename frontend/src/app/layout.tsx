import type { Metadata } from "next";
import { headers } from "next/headers";
import { dashboardAuth } from "@/lib/server/dashboard-auth";
import "./globals.css";
import { Providers } from "@/components/providers";

// The title is constant on purpose: the desktop launcher finds the app window by it.
export const metadata: Metadata = {
  title: "PollPoint QA Agent",
  description: "Scheduled survey automation with respondent profiles, automatic recovery and auditable runs.",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Protect rendering as well as API access if middleware is skipped upstream.
  const requestHeaders = await headers();
  const denied = await dashboardAuth(new Request(`http://${requestHeaders.get("host") || "localhost"}/`, { headers: requestHeaders }));
  if (denied) return <html lang="en"><body><p>Dashboard authentication required. Check server configuration and sign in.</p></body></html>;
  return (
    <html lang="en" className="dark" suppressHydrationWarning>
      <body className="font-sans" suppressHydrationWarning>
        {/* The desktop launcher opens this window before the API is up. */}
        <Providers desktop={Boolean(process.env.SURVEY_AGENT_STATUS_FILE)}>{children}</Providers>
      </body>
    </html>
  );
}
