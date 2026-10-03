"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { signup } from "@/lib/api";
import { useMe } from "@/components/AuthProvider";
import { Button, ErrorBox, Field, Input } from "@/components/ui";
import { AuthCard } from "@/components/AuthCard";

export default function SignupPage() {
  const [f, setF] = useState({ email: "", password: "", full_name: "", organization_name: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const router = useRouter();
  const { reload } = useMe();
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  return (
    <AuthCard title="Create your organization">
      <form className="space-y-4" onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError(null);
        try {
          await signup(f);
          await reload();
          router.replace("/projects");
        } catch (err: any) {
          setError(err.message);
        } finally {
          setBusy(false);
        }
      }}>
        <ErrorBox error={error} />
        <Field label="Full name"><Input value={f.full_name} onChange={set("full_name")} /></Field>
        <Field label="Organization"><Input required minLength={2} value={f.organization_name} onChange={set("organization_name")} /></Field>
        <Field label="Work email"><Input type="email" required value={f.email} onChange={set("email")} /></Field>
        <Field label="Password" hint="At least 10 characters, mixing 3 of: lowercase, uppercase, digits, symbols.">
          <Input type="password" autoComplete="new-password" required minLength={10} value={f.password} onChange={set("password")} />
        </Field>
        <Button variant="primary" busy={busy} className="w-full justify-center" type="submit">Create account</Button>
        <p className="text-center text-sm text-ink-muted">Have an account? <Link className="text-brand" href="/login">Sign in</Link></p>
      </form>
    </AuthCard>
  );
}
