"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { login } from "@/lib/api";
import { useMe } from "@/components/AuthProvider";
import { Button, ErrorBox, Field, Input } from "@/components/ui";
import { AuthCard } from "@/components/AuthCard";

function LoginForm() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const router = useRouter();
  const next = useSearchParams().get("next") || "/projects";
  const { reload } = useMe();
  return (
    <form className="space-y-4" onSubmit={async (e) => {
      e.preventDefault();
      setBusy(true);
      setError(null);
      try {
        await login(email, password);
        await reload();
        router.replace(next.startsWith("/") && !next.startsWith("//") ? next : "/projects");
      } catch (err: any) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
    }}>
      <ErrorBox error={error} />
      <Field label="Email"><Input type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
      <Field label="Password"><Input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
      <Button variant="primary" busy={busy} className="w-full justify-center" type="submit">Sign in</Button>
      <p className="text-center text-sm text-ink-muted">No account? Ask an administrator of your organization to add you. <Link className="text-brand" href="/signup">First-time setup</Link></p>
    </form>
  );
}

export default function LoginPage() {
  return (
    <AuthCard title="Sign in"><Suspense><LoginForm /></Suspense></AuthCard>
  );
}
