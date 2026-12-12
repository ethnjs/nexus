"use client";

import { Button } from "@/components/ui/Button";

interface ProfileQuestionProps {
  question: React.ReactNode;
  required?: boolean;
  children: React.ReactNode;
  onSkip?: () => void;
  onNext?: () => void;
  isActive?: boolean;
}

export function ProfileQuestion({
  question,
  required = false,
  children,
  onSkip = undefined,
  onNext = undefined,
  isActive = false,
}: ProfileQuestionProps) {
  const showSkip = !!onSkip;
  const showNext = !!onNext;
  const showActions = isActive && (showSkip || showNext);

  return (
    <div>
      {/* Styled like Input's label, so a question reads the same as the fields beside it. */}
      <div
        style={{
          display: "block",
          marginBottom: "6px",
          fontFamily: "var(--font-sans)",
          fontSize: "11px",
          fontWeight: 600,
          textTransform: "uppercase",
          letterSpacing: "0.07em",
          color: "var(--color-text-tertiary)",
        }}
      >
        {question}
        {required && <span style={{ color: "var(--color-danger)", marginLeft: "3px" }}>*</span>}
      </div>

      {children}

      {showActions && (
        <div
          style={{
            marginTop: "14px",
            display: "flex",
            justifyContent: "flex-end",
            gap: "8px",
          }}
        >
          {showSkip && (
            <Button type="button" variant="secondary" onClick={onSkip}>
              Skip
            </Button>
          )}
          {showNext && (
            <Button type="button" variant="primary" onClick={onNext}>
              Next
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
