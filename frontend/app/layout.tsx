import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";
import { AuthProvider } from "@/components/AuthProvider";
import { PRODUCT_NAME } from "@/components/Logo";
import { Shell } from "@/components/Shell";
import { ConfirmProvider, ToastProvider } from "@/components/ui";

const sans = localFont({ variable: "--font-sans", display: "swap", src: [
  { path: "./fonts/ibm-plex-sans-latin-400-normal.woff2", weight: "400" },
  { path: "./fonts/ibm-plex-sans-latin-500-normal.woff2", weight: "500" },
  { path: "./fonts/ibm-plex-sans-latin-600-normal.woff2", weight: "600" }] });
const mono = localFont({ variable: "--font-mono", display: "swap", src: [
  { path: "./fonts/ibm-plex-mono-latin-400-normal.woff2", weight: "400" },
  { path: "./fonts/ibm-plex-mono-latin-500-normal.woff2", weight: "500" }] });

export const metadata: Metadata = { title: PRODUCT_NAME, description: "Automated website testing with verified results" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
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
