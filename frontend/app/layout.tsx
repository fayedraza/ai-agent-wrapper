import type { Metadata } from "next";
import { THEME_SCRIPT } from "@/lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI Agent Wrapper",
  description: "Multi-provider AI agent orchestration and hand-off, replacing the terminal.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    // The script below sets the colours on it before React starts.
    <html lang="en" className="h-full antialiased" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
