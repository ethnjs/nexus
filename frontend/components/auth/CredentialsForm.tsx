"use client";

import { type ReactNode, useState } from "react";
import { PasswordChecklist } from "@/components/auth/PasswordChecklist";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import {
  checkPassword,
  EMPTY_PASSWORD_CHECKS,
  type PasswordChecks,
  validateEmail,
  validatePassword,
} from "@/lib/auth";

interface CredentialsFormProps {
  // Omit both to render a password-only form.
  email?: string;
  onEmailChange?: (value: string) => void;
  onSubmit: (password: string) => void | Promise<void>;
  submitLabel: string;
  loading?: boolean;
  formError?: string;
  /** The email came from an invitation, so it can't be edited. Says why under the field. */
  lockedEmailReason?: string;
  /** Rendered just above the submit button. */
  children?: ReactNode;
}

export function CredentialsForm({
  email,
  onEmailChange,
  onSubmit,
  submitLabel,
  loading = false,
  formError,
  lockedEmailReason,
  children,
}: CredentialsFormProps) {
  const locked = !!lockedEmailReason;
  const showEmail = email !== undefined && !!onEmailChange;

  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [checks, setChecks] = useState<PasswordChecks>(EMPTY_PASSWORD_CHECKS);
  const [errors, setErrors] = useState<{
    email?: string;
    password?: string;
    confirm_password?: string;
  }>({});

  async function handleSubmit(e: React.SyntheticEvent) {
    e.preventDefault();
    setErrors({});

    const nextErrors = {
      email: showEmail ? (validateEmail(email!) ?? undefined) : undefined,
      password: validatePassword(password) ?? undefined,
      confirm_password: password !== confirmPassword ? "Passwords don't match." : undefined,
    };

    if (Object.values(nextErrors).some(Boolean)) {
      setErrors(nextErrors);
      return;
    }

    await onSubmit(password);
  }

  return (
    <form
      onSubmit={handleSubmit}
      noValidate
      style={{ display: "flex", flexDirection: "column", gap: "16px" }}
    >
      {showEmail && (
        <Input
          font="sans"
          label="Email"
          type="email"
          placeholder="you@email.com"
          value={email}
          onChange={(e) => {
            onEmailChange!(e.target.value);
            setErrors((er) => ({ ...er, email: undefined }));
          }}
          autoComplete="email"
          autoFocus={!locked}
          locked={locked}
          helper={lockedEmailReason}
          error={errors.email}
          fullWidth
        />
      )}
      <Input
        font="sans"
        label="Password"
        type="password"
        placeholder="••••••••"
        value={password}
        onChange={(e) => {
          setPassword(e.target.value);
          setChecks(checkPassword(e.target.value, confirmPassword));
          setErrors((er) => ({ ...er, password: undefined }));
        }}
        autoComplete="new-password"
        autoFocus={!showEmail || locked}
        error={errors.password}
        fullWidth
      />

      {password && (
        <>
          <Input
            font="sans"
            label="Confirm Password"
            type="password"
            placeholder="••••••••"
            value={confirmPassword}
            onChange={(e) => {
              setConfirmPassword(e.target.value);
              setChecks(checkPassword(password, e.target.value));
              setErrors((er) => ({ ...er, confirm_password: undefined }));
            }}
            autoComplete="new-password"
            error={errors.confirm_password}
            fullWidth
          />
          <PasswordChecklist checks={checks} />
        </>
      )}

      {children}

      {formError && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "14px",
            color: "var(--color-danger)",
            margin: 0,
          }}
        >
          {formError}
        </p>
      )}
      <Button type="submit" loading={loading} fullWidth style={{ marginTop: "8px" }}>
        {submitLabel}
      </Button>
    </form>
  );
}
