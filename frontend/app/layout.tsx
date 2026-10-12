import type { Metadata } from "next";
import "./globals.css";
import { AuthProvider } from "@/components/AuthProvider";
import { Shell } from "@/components/Shell";
import { ConfirmProvider, ToastProvider } from "@/components/ui";

export const metadata: Metadata = { title: "QA Automation Platform", description: "AI-powered QA automation" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <ToastProvider>
          <ConfirmProvider>
            <AuthProvider>
              <Shell>{children}</Shell>
            </AuthProvider>
          </ConfirmProvider>
        </ToastProvider>
      </body>
    </html>
  );
}
