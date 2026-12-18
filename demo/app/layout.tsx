import type { Metadata } from "next";
import "@fontsource-variable/inter/index.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "Orchestrator · Incident triage by Yassine Kraiem",
  description:
    "Inspect an AI triage decision, review an outbound action and see how retries behave under network failures in a safe simulator.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
