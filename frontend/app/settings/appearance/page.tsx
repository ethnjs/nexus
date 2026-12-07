"use client";

import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Badge } from "@/components/ui/Badge";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { PageHeader } from "@/components/ui/PageHeader";
import { type ThemePreference, useTheme } from "@/lib/useTheme";

const THEME_OPTIONS = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "system", label: "System" },
];

export default function AppearanceSettingsPage() {
  const { preference, setPreference } = useTheme();

  return (
    <div>
      <PageHeader heading="Appearance" />

      <SettingsSection>
        <SettingsRow
          last
          alignEnd
          label={
            <span style={{ display: "inline-flex", alignItems: "center", gap: "8px" }}>
              Theme <Badge>Beta</Badge>
            </span>
          }
          helper="Saved on this browser. Dark mode is in beta, so some screens may still look off."
        >
          <ButtonGroup
            options={THEME_OPTIONS}
            value={preference}
            onChange={(value) => setPreference(value as ThemePreference)}
          />
        </SettingsRow>
      </SettingsSection>
    </div>
  );
}
