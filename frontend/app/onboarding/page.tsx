"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { ConfirmDateOfBirthModal } from "@/components/auth/ConfirmDateOfBirthModal";
import { ParentConsentCheckbox } from "@/components/auth/ParentConsentCheckbox";
import shell from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import {
  type CompetitionExperienceDraft,
  CompetitionExperienceSpreadsheet,
  competitionDraftToItem,
  competitionExperienceToDraft,
  isCompetitionRowValid,
  isVolunteerRowValid,
  type VolunteerExperienceDraft,
  VolunteerExperienceSpreadsheet,
  volunteerDraftToItem,
  volunteerExperienceToDraft,
} from "@/components/profile/ExperienceTables";
import { ProfileCard } from "@/components/profile/ProfileCard";
import {
  DietaryRestrictionField,
  EmployerField,
  GraduationYearField,
  MajorField,
  PronounsField,
  profileAnswerErrors,
  ShirtSizeField,
  StudentStatusField,
  scrollToTopmost,
  UniversityField,
  YearLevelField,
  YesNoField,
} from "@/components/profile/ProfileFields";
import { ProfileQuestion } from "@/components/profile/ProfileQuestion";
import { Button } from "@/components/ui/Button";
import { DatePicker } from "@/components/ui/DatePicker";
import { IconInfo } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import { Tooltip } from "@/components/ui/Tooltip";
import {
  ApiError,
  apiErrorCode,
  type CanonicalEvent,
  canonicalEventsApi,
  type SHIRT_SIZE,
  type STUDENT_STATUS,
  type University,
  type UserMeFull,
  universitiesApi,
  usersApi,
} from "@/lib/api";
import {
  DATE_OF_BIRTH_DISCLAIMER,
  formatPhone,
  leaveForAgeRestriction,
  safeRedirectPath,
  validateDateOfBirth,
  validatePhone,
} from "@/lib/auth";
import { todayLocalDateString } from "@/lib/date";
import { useAuth } from "@/lib/useAuth";
import { useFormattedInputChange } from "@/lib/useFormattedInput";
import styles from "./Onboarding.module.css";

const STATE = {
  NAME: 1,
  PHONE: 2,
  DATE_OF_BIRTH: 3,
  PRONOUNS: 4,
  STUDENT_STATUS: 5,
  UNIVERSITY: 6,
  EMPLOYER: 7,
  COMPETED_BEFORE: 8,
  COMPETITION_EXP: 9,
  VOLUNTEERED_BEFORE: 10,
  VOLUNTEERING_EXP: 11,
  SHIRT_SIZE: 12,
  DIETARY_RESTRICTIONS: 13,
  DIETARY_TEXT: 14,
  COMPLETE: 15,
} as const;

const NO_EXPERIENCE_ROWS = "Add at least one entry, or skip this question.";

interface ProfileDraft {
  date_of_birth?: string;
  pronouns?: string;
  student_status?: STUDENT_STATUS;
  university_id?: number;
  university_name?: string;
  major?: string;
  year_level?: number;
  graduation_year?: number;
  employer?: string;
  has_competition_experience?: boolean;
  has_volunteer_experience?: boolean;
  shirt_size?: SHIRT_SIZE;
  dietary_restriction?: string;
}

interface OnboardingAnswers {
  name: { first: string; last: string };
  phone: string;
  profile: ProfileDraft;
  competitionRows: CompetitionExperienceDraft[];
  volunteerRows: VolunteerExperienceDraft[];
  hasDietary: boolean | null;
}

// The first question at or after `from` that still needs an answer, so saved
// answers show as already passed instead of being asked again.
function firstUnansweredState(a: OnboardingAnswers, from: number): number {
  const p = a.profile;
  const isStudent = p.student_status === "Undergraduate" || p.student_status === "Graduate";
  const hasCompetition = !!p.has_competition_experience || a.competitionRows.length > 0;
  const hasVolunteer = !!p.has_volunteer_experience || a.volunteerRows.length > 0;
  const unanswered: [number, boolean][] = [
    [STATE.NAME, !a.name.first.trim() || !a.name.last.trim()],
    [STATE.PHONE, !!validatePhone(a.phone)],
    [STATE.DATE_OF_BIRTH, !!validateDateOfBirth(p.date_of_birth ?? "")],
    // Optional, so it only stops a user who hasn't got past it yet.
    [STATE.PRONOUNS, !p.pronouns?.trim() && !p.student_status],
    [STATE.STUDENT_STATUS, !p.student_status],
    [
      STATE.UNIVERSITY,
      isStudent && (!p.university_id || !p.major || !p.year_level || !p.graduation_year),
    ],
    [STATE.EMPLOYER, p.student_status === "Non-Student" && !p.employer?.trim()],
    [STATE.COMPETED_BEFORE, p.has_competition_experience == null && !hasCompetition],
    [
      STATE.COMPETITION_EXP,
      hasCompetition &&
        (a.competitionRows.length === 0 || !a.competitionRows.every(isCompetitionRowValid)),
    ],
    [STATE.VOLUNTEERED_BEFORE, p.has_volunteer_experience == null && !hasVolunteer],
    [
      STATE.VOLUNTEERING_EXP,
      hasVolunteer && (a.volunteerRows.length === 0 || !a.volunteerRows.every(isVolunteerRowValid)),
    ],
    [STATE.SHIRT_SIZE, !p.shirt_size],
    [STATE.DIETARY_RESTRICTIONS, a.hasDietary === null],
    [STATE.DIETARY_TEXT, !!a.hasDietary && !p.dietary_restriction?.trim()],
  ];
  return unanswered.find(([state, missing]) => state >= from && missing)?.[0] ?? STATE.COMPLETE;
}

export default function OnboardingPage() {
  return (
    <Suspense fallback={<LoadingState />}>
      <OnboardingContent />
    </Suspense>
  );
}

function OnboardingContent() {
  const { user: currentUser, loading: authLoading } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const redirect = safeRedirectPath(searchParams.get("redirect"));

  const [original, setOriginal] = useState<UserMeFull | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [state, setState] = useState<number>(STATE.NAME);
  const [loading, setLoading] = useState(false);

  const [name, setName] = useState<{ first: string; last: string }>({ first: "", last: "" });
  const [phone, setPhone] = useState("");
  const handlePhoneChange = useFormattedInputChange(phone, setPhone, formatPhone, (v) =>
    v.replace(/\D/g, "").slice(0, 10),
  );

  const [profileData, setProfileData] = useState<ProfileDraft>({});
  const [events, setEvents] = useState<CanonicalEvent[]>([]);
  const [universities, setUniversities] = useState<University[]>([]);
  const [competitionRows, setCompetitionRows] = useState<CompetitionExperienceDraft[]>([]);
  const [volunteerRows, setVolunteerRows] = useState<VolunteerExperienceDraft[]>([]);
  const [hasDietary, setHasDietary] = useState<boolean | null>(null);

  // The date of birth is saved on its own step, so an age check happens before the rest.
  const [savedDateOfBirth, setSavedDateOfBirth] = useState<string | undefined>(undefined);
  const [confirmingDateOfBirth, setConfirmingDateOfBirth] = useState<string | null>(null);
  const [confirmedDateOfBirth, setConfirmedDateOfBirth] = useState<string | null>(null);
  const [needsParentConsent, setNeedsParentConsent] = useState(false);
  const [parentConsent, setParentConsent] = useState(false);

  const [errors, setErrors] = useState<Record<string, string | undefined>>({});
  const [showCompetitionRowErrors, setShowCompetitionRowErrors] = useState(false);
  const [showVolunteerRowErrors, setShowVolunteerRowErrors] = useState(false);
  const competitionSectionRef = useRef<HTMLDivElement>(null);
  const volunteerSectionRef = useRef<HTMLDivElement>(null);

  // ── Effective flags — derived from actual row presence, not just the stored flag ──
  const effectiveHasCompetitionExp =
    !!profileData.has_competition_experience || competitionRows.length > 0;
  const effectiveHasVolunteerExp =
    !!profileData.has_volunteer_experience || volunteerRows.length > 0;
  const competitionLocked = effectiveHasCompetitionExp && competitionRows.length > 0;
  const volunteerLocked = effectiveHasVolunteerExp && volunteerRows.length > 0;

  useEffect(() => {
    if (authLoading) return;

    if (!currentUser) {
      router.replace("/");
      return;
    }

    if (currentUser.is_onboarding_complete) {
      router.replace(redirect ?? "/dashboard");
      return;
    }

    usersApi
      .meFull()
      .then((user) => {
        const answers: OnboardingAnswers = {
          name: { first: user.first_name ?? "", last: user.last_name ?? "" },
          phone: user.phone ?? "",
          profile: {
            date_of_birth: user.date_of_birth ?? undefined,
            pronouns: user.pronouns ?? undefined,
            student_status: user.student_status ?? undefined,
            university_id: (user.university ?? user.suggested_university)?.id,
            university_name: (user.university ?? user.suggested_university)?.name,
            major: user.major ?? undefined,
            year_level: user.year_level ?? undefined,
            graduation_year: user.graduation_year ?? undefined,
            employer: user.employer ?? undefined,
            has_competition_experience: user.has_competition_experience ?? undefined,
            has_volunteer_experience: user.has_volunteer_experience ?? undefined,
            shirt_size: user.shirt_size ?? undefined,
            dietary_restriction: user.dietary_restriction ?? undefined,
          },
          competitionRows: user.competition_experience.map(competitionExperienceToDraft),
          volunteerRows: user.volunteer_experience.map(volunteerExperienceToDraft),
          hasDietary:
            user.dietary_restriction !== null ? user.dietary_restriction !== "None" : null,
        };
        setOriginal(user);
        setSavedDateOfBirth(user.date_of_birth ?? undefined);
        setName(answers.name);
        setPhone(answers.phone);
        setProfileData(answers.profile);
        setHasDietary(answers.hasDietary);
        setCompetitionRows(answers.competitionRows);
        setVolunteerRows(answers.volunteerRows);
        setState(firstUnansweredState(answers, STATE.NAME));
      })
      .catch(() => setLoadError("Failed to load your account."));

    canonicalEventsApi
      .list()
      .then(setEvents)
      .catch(() => {});
    universitiesApi
      .list()
      .then(setUniversities)
      .catch(() => {});
  }, [authLoading, currentUser, router, redirect]);

  function advance(target: number) {
    setState(
      firstUnansweredState(
        { name, phone, profile: profileData, competitionRows, volunteerRows, hasDietary },
        target,
      ),
    );
  }

  async function saveDateOfBirth(value: string) {
    try {
      await usersApi.updateMe({ date_of_birth: value, parent_consent: parentConsent });
      setSavedDateOfBirth(value);
      setNeedsParentConsent(false);
      advance(STATE.PRONOUNS);
    } catch (error: unknown) {
      const code = apiErrorCode(error);
      if (code === "under_minimum_age") {
        leaveForAgeRestriction(savedDateOfBirth !== undefined);
      } else if (code === "parent_consent_required") {
        setNeedsParentConsent(true);
      } else {
        setErrors((er) => ({
          ...er,
          date_of_birth: error instanceof ApiError ? error.message : "Something went wrong.",
        }));
      }
    }
  }

  function confirmDateOfBirth() {
    const value = profileData.date_of_birth ?? "";
    const err = validateDateOfBirth(value);
    if (err) {
      setErrors((er) => ({ ...er, date_of_birth: err }));
      return;
    }
    if (value === savedDateOfBirth) {
      advance(STATE.PRONOUNS);
      return;
    }
    if (needsParentConsent && !parentConsent) {
      setErrors((er) => ({ ...er, parent_consent: "Check this box to continue." }));
      return;
    }
    if (value === confirmedDateOfBirth) {
      void saveDateOfBirth(value);
      return;
    }
    setConfirmingDateOfBirth(value);
  }

  function validateCompetitionRows(): boolean {
    if (competitionRows.length === 0) {
      setErrors((er) => ({ ...er, competition_exp: NO_EXPERIENCE_ROWS }));
      return false;
    }
    if (!competitionRows.every(isCompetitionRowValid)) {
      setShowCompetitionRowErrors(true);
      return false;
    }
    return true;
  }

  function validateVolunteerRows(): boolean {
    if (volunteerRows.length === 0) {
      setErrors((er) => ({ ...er, volunteering_exp: NO_EXPERIENCE_ROWS }));
      return false;
    }
    if (!volunteerRows.every(isVolunteerRowValid)) {
      setShowVolunteerRowErrors(true);
      return false;
    }
    return true;
  }

  // Every required answer's error, by field. Each step's Next checks its own fields and Complete
  // checks them all, so an answer emptied after its step still stops the submit.
  function answerErrors(): Record<string, string> {
    const ers: Record<string, string> = {};
    if (!name.first.trim()) ers.first_name = "Cannot be empty.";
    if (!name.last.trim()) ers.last_name = "Cannot be empty.";
    const phoneErr = validatePhone(phone);
    if (phoneErr) ers.phone = phoneErr;
    const dobErr = validateDateOfBirth(profileData.date_of_birth ?? "");
    if (dobErr) ers.date_of_birth = dobErr;
    else if (profileData.date_of_birth !== savedDateOfBirth) {
      ers.date_of_birth = "Select Next to confirm your date of birth.";
    }
    return { ...ers, ...profileAnswerErrors(profileData, hasDietary) };
  }

  function nextStep(fields: string[], target: number) {
    const all = answerErrors();
    const ers = Object.fromEntries(fields.filter((f) => all[f]).map((f) => [f, all[f]]));
    if (Object.keys(ers).length > 0) setErrors((er) => ({ ...er, ...ers }));
    else advance(target);
  }

  async function handleSubmit(e: React.SyntheticEvent) {
    e.preventDefault();
    if (!original) return;

    const ers = answerErrors();
    const competitionOk = !effectiveHasCompetitionExp || validateCompetitionRows();
    const volunteerOk = !effectiveHasVolunteerExp || validateVolunteerRows();
    if (Object.keys(ers).length > 0 || !competitionOk || !volunteerOk) {
      setErrors((er) => ({ ...er, ...ers }));
      const form = e.currentTarget;
      scrollToTopmost([
        ...Object.keys(ers).map((field) =>
          form.querySelector(
            `[data-field="${field === "first_name" || field === "last_name" ? "name" : field}"]`,
          ),
        ),
        competitionOk ? null : competitionSectionRef.current,
        volunteerOk ? null : volunteerSectionRef.current,
      ]);
      return;
    }

    setLoading(true);
    setErrors({});

    const {
      university_name: _university_name,
      date_of_birth: _date_of_birth,
      ...restProfileData
    } = profileData;

    const cleaned: Record<string, unknown> = {
      first_name: name.first,
      last_name: name.last,
      phone,
      ...restProfileData,
      has_competition_experience:
        competitionRows.length > 0 ? true : profileData.has_competition_experience,
      has_volunteer_experience:
        volunteerRows.length > 0 ? true : profileData.has_volunteer_experience,
    };

    if (cleaned.student_status === "Undergraduate" || cleaned.student_status === "Graduate") {
      cleaned.employer = undefined;
    } else if (cleaned.student_status === "Non-Student") {
      cleaned.university_id =
        cleaned.major =
        cleaned.year_level =
        cleaned.graduation_year =
          undefined;
    } else {
      cleaned.student_status =
        cleaned.employer =
        cleaned.university_id =
        cleaned.major =
        cleaned.year_level =
        cleaned.graduation_year =
          undefined;
    }

    for (const key of Object.keys(cleaned)) {
      if (cleaned[key] === "") cleaned[key] = null;
    }
    // GraduationYearField emits `undefined` (not "") when cleared, since it
    // parses the raw text to a number — normalize separately.
    if (cleaned.graduation_year === undefined) cleaned.graduation_year = null;

    try {
      await usersApi.updateMe(cleaned);
      // An empty list deletes saved rows, which is right when the answer is No.
      await Promise.all([
        usersApi.replaceCompetitionExperience(
          effectiveHasCompetitionExp ? competitionRows.map(competitionDraftToItem) : [],
        ),
        usersApi.replaceVolunteerExperience(
          effectiveHasVolunteerExp ? volunteerRows.map(volunteerDraftToItem) : [],
        ),
      ]);

      window.location.href = redirect ?? "/dashboard";
    } catch (error: unknown) {
      setErrors({
        form: error instanceof ApiError ? error.message : "Something went wrong. Try again.",
      });
    } finally {
      setLoading(false);
    }
  }

  if (authLoading || (!original && !loadError)) {
    return <LoadingState />;
  }

  if (loadError || !original) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-tertiary)",
        }}
      >
        {loadError ?? "Something went wrong."}
      </p>
    );
  }

  return (
    <div className={shell.standalone}>
      <Topbar showWordmark showAvatar="onboarding" />
      <div className={`${shell.standaloneScroll} ${styles.page}`}>
        <div className={styles.container}>
          <PageHeader heading="Complete Your Profile" />

          <form onSubmit={handleSubmit} noValidate className={styles.form}>
            <ProfileCard>
              <ProfileQuestion
                question="What is your name?"
                required
                onNext={() => nextStep(["first_name", "last_name"], STATE.PHONE)}
                isActive={state === STATE.NAME}
              >
                <div
                  data-field="name"
                  style={{ display: "flex", flexDirection: "column", gap: "10px" }}
                >
                  <Input
                    label="First Name"
                    type="text"
                    font="sans"
                    value={name.first}
                    onChange={(e) => {
                      setName((n) => ({ ...n, first: e.target.value.slice(0, 100) }));
                      setErrors((er) => ({ ...er, first_name: undefined }));
                    }}
                    autoComplete="given-name"
                    maxLength={100}
                    error={errors.first_name}
                    fullWidth
                  />
                  <Input
                    label="Last Name"
                    type="text"
                    font="sans"
                    value={name.last}
                    onChange={(e) => {
                      setName((n) => ({ ...n, last: e.target.value.slice(0, 100) }));
                      setErrors((er) => ({ ...er, last_name: undefined }));
                    }}
                    autoComplete="family-name"
                    maxLength={100}
                    error={errors.last_name}
                    fullWidth
                  />
                </div>
              </ProfileQuestion>
            </ProfileCard>

            {state >= STATE.PHONE && (
              <ProfileCard>
                <ProfileQuestion
                  question="What is your phone number?"
                  required
                  onNext={() => nextStep(["phone"], STATE.DATE_OF_BIRTH)}
                  isActive={state === STATE.PHONE}
                >
                  <div data-field="phone">
                    <Input
                      type="tel"
                      font="sans"
                      value={formatPhone(phone)}
                      onChange={(e) => {
                        handlePhoneChange(e);
                        setErrors((er) => ({ ...er, phone: undefined }));
                      }}
                      autoComplete="tel"
                      error={errors.phone}
                      fullWidth
                    />
                  </div>
                </ProfileQuestion>
              </ProfileCard>
            )}

            {state >= STATE.DATE_OF_BIRTH && (
              <ProfileCard>
                <ProfileQuestion
                  question={
                    <span style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}>
                      What is your date of birth?
                      <Tooltip
                        variant="info"
                        message={DATE_OF_BIRTH_DISCLAIMER}
                        showIcon={false}
                        maxWidth={400}
                      >
                        <span style={{ display: "flex", color: "var(--color-text-tertiary)" }}>
                          <IconInfo size={13} />
                        </span>
                      </Tooltip>
                    </span>
                  }
                  required
                  onNext={confirmDateOfBirth}
                  // Next stays available after this step, to save a date edited later.
                  isActive={
                    state === STATE.DATE_OF_BIRTH || profileData.date_of_birth !== savedDateOfBirth
                  }
                >
                  <div
                    data-field="date_of_birth"
                    style={{ display: "flex", flexDirection: "column", gap: "12px" }}
                  >
                    <DatePicker
                      required
                      aria-label="Date of birth"
                      value={profileData.date_of_birth ?? ""}
                      max={todayLocalDateString()}
                      onChange={(v) => {
                        setProfileData((d) => ({ ...d, date_of_birth: v }));
                        setErrors((er) => ({ ...er, date_of_birth: undefined }));
                      }}
                      error={errors.date_of_birth}
                      fullWidth
                    />
                    {needsParentConsent && (
                      <ParentConsentCheckbox
                        checked={parentConsent}
                        onChange={(checked) => {
                          setParentConsent(checked);
                          setErrors((er) => ({ ...er, parent_consent: undefined }));
                        }}
                        error={errors.parent_consent}
                      />
                    )}
                  </div>
                </ProfileQuestion>
              </ProfileCard>
            )}

            {state >= STATE.PRONOUNS && (
              <ProfileCard>
                <ProfileQuestion
                  question="What are your pronouns?"
                  onSkip={() => advance(STATE.STUDENT_STATUS)}
                  onNext={() => advance(STATE.STUDENT_STATUS)}
                  isActive={state === STATE.PRONOUNS}
                >
                  <PronounsField
                    value={profileData.pronouns ?? ""}
                    onChange={(v) => setProfileData((d) => ({ ...d, pronouns: v }))}
                  />
                </ProfileQuestion>
              </ProfileCard>
            )}

            {state >= STATE.STUDENT_STATUS && (
              <ProfileCard>
                <ProfileQuestion
                  question="What is your student status?"
                  required
                  isActive={state === STATE.STUDENT_STATUS}
                >
                  <StudentStatusField
                    value={profileData.student_status}
                    onChange={(v) => {
                      setProfileData((d) => ({ ...d, student_status: v }));
                      if (state >= STATE.STUDENT_STATUS + 3) return;
                      if (v === "Undergraduate" || v === "Graduate") {
                        setState(STATE.UNIVERSITY);
                      } else if (v === "Non-Student") {
                        setState(STATE.EMPLOYER);
                      }
                    }}
                  />
                </ProfileQuestion>

                {state >= STATE.UNIVERSITY &&
                  (profileData.student_status === "Undergraduate" ||
                    profileData.student_status === "Graduate") && (
                    <>
                      <ProfileQuestion question="What university do you attend?" required>
                        <div data-field="university">
                          <UniversityField
                            universities={universities}
                            value={profileData.university_name ?? ""}
                            error={errors.university}
                            onChange={(text, universityId) => {
                              setProfileData((d) => ({
                                ...d,
                                university_name: text,
                                university_id: universityId ?? undefined,
                              }));
                              setErrors((er) => ({ ...er, university: undefined }));
                            }}
                          />
                        </div>
                      </ProfileQuestion>
                      <ProfileQuestion question="What is your major?" required>
                        <div data-field="major">
                          <MajorField
                            value={profileData.major}
                            error={errors.major}
                            onChange={(v) => {
                              setProfileData((d) => ({ ...d, major: v }));
                              setErrors((er) => ({ ...er, major: undefined }));
                            }}
                          />
                        </div>
                      </ProfileQuestion>
                      <ProfileQuestion question="What is your grade level?" required>
                        <div data-field="year_level">
                          <YearLevelField
                            value={profileData.year_level}
                            error={errors.year_level}
                            onChange={(v) => {
                              setProfileData((d) => ({ ...d, year_level: v }));
                              setErrors((er) => ({ ...er, year_level: undefined }));
                            }}
                          />
                        </div>
                      </ProfileQuestion>
                      <ProfileQuestion
                        question="What is your projected graduation year?"
                        required
                        onNext={() =>
                          nextStep(
                            ["university", "major", "year_level", "graduation_year"],
                            STATE.COMPETED_BEFORE,
                          )
                        }
                        isActive={state === STATE.UNIVERSITY}
                      >
                        <div data-field="graduation_year">
                          <GraduationYearField
                            value={profileData.graduation_year}
                            error={errors.graduation_year}
                            onValidate={(err) =>
                              setErrors((er) => ({ ...er, graduation_year: err }))
                            }
                            onChange={(v) => setProfileData((d) => ({ ...d, graduation_year: v }))}
                          />
                        </div>
                      </ProfileQuestion>
                    </>
                  )}

                {state >= STATE.EMPLOYER && profileData.student_status === "Non-Student" && (
                  <ProfileQuestion
                    question="Who is your employer?"
                    required
                    onNext={() => nextStep(["employer"], STATE.COMPETED_BEFORE)}
                    isActive={state === STATE.EMPLOYER}
                  >
                    <div data-field="employer">
                      <EmployerField
                        value={profileData.employer}
                        error={errors.employer}
                        onChange={(v) => {
                          setProfileData((d) => ({ ...d, employer: v }));
                          setErrors((er) => ({ ...er, employer: undefined }));
                        }}
                      />
                    </div>
                  </ProfileQuestion>
                )}
              </ProfileCard>
            )}

            {state >= STATE.COMPETED_BEFORE && (
              <ProfileCard>
                <ProfileQuestion
                  question="Have you competed in Science Olympiad before?"
                  required
                  isActive={state === STATE.COMPETED_BEFORE}
                >
                  <div>
                    <YesNoField
                      value={
                        effectiveHasCompetitionExp
                          ? true
                          : (profileData.has_competition_experience ?? null)
                      }
                      onChange={(val) => {
                        setProfileData((d) => ({ ...d, has_competition_experience: val }));
                        if (state >= STATE.COMPETED_BEFORE + 2) return;
                        if (val) setState(STATE.COMPETITION_EXP);
                        else advance(STATE.VOLUNTEERED_BEFORE);
                      }}
                      locked={competitionLocked}
                    />
                    {competitionLocked && (
                      <p
                        style={{
                          fontFamily: "var(--font-sans)",
                          fontSize: "12px",
                          color: "var(--color-text-tertiary)",
                          marginTop: "6px",
                        }}
                      >
                        Remove all competition experience entries below to change this.
                      </p>
                    )}
                  </div>
                </ProfileQuestion>

                {effectiveHasCompetitionExp && (
                  <div ref={competitionSectionRef}>
                    <ProfileQuestion
                      question="Add your competition experience."
                      onSkip={() => {
                        setProfileData((d) => ({ ...d, has_competition_experience: false }));
                        setCompetitionRows([]);
                        setShowCompetitionRowErrors(false);
                        setErrors((er) => ({ ...er, competition_exp: undefined }));
                        advance(STATE.VOLUNTEERED_BEFORE);
                      }}
                      onNext={() => {
                        if (!validateCompetitionRows()) return;
                        setShowCompetitionRowErrors(false);
                        advance(STATE.VOLUNTEERED_BEFORE);
                      }}
                      isActive={state === STATE.COMPETITION_EXP}
                    >
                      <CompetitionExperienceSpreadsheet
                        mode="edit"
                        rows={competitionRows}
                        onChange={(rows) => {
                          setCompetitionRows(rows);
                          setErrors((er) => ({ ...er, competition_exp: undefined }));
                        }}
                        showErrors={showCompetitionRowErrors}
                        events={events}
                      />
                      {errors.competition_exp && (
                        <p
                          style={{
                            fontFamily: "var(--font-sans)",
                            fontSize: "13px",
                            color: "var(--color-danger)",
                            marginTop: "6px",
                          }}
                        >
                          {errors.competition_exp}
                        </p>
                      )}
                    </ProfileQuestion>
                  </div>
                )}
              </ProfileCard>
            )}

            {state >= STATE.VOLUNTEERED_BEFORE && (
              <ProfileCard>
                <ProfileQuestion
                  question="Have you volunteered for Science Olympiad before?"
                  required
                  isActive={state === STATE.VOLUNTEERED_BEFORE}
                >
                  <div>
                    <YesNoField
                      value={
                        effectiveHasVolunteerExp
                          ? true
                          : (profileData.has_volunteer_experience ?? null)
                      }
                      onChange={(val) => {
                        setProfileData((d) => ({ ...d, has_volunteer_experience: val }));
                        if (state >= STATE.SHIRT_SIZE) return;
                        if (val) setState(STATE.VOLUNTEERING_EXP);
                        else advance(STATE.SHIRT_SIZE);
                      }}
                      locked={volunteerLocked}
                    />
                    {volunteerLocked && (
                      <p
                        style={{
                          fontFamily: "var(--font-sans)",
                          fontSize: "12px",
                          color: "var(--color-text-tertiary)",
                          marginTop: "6px",
                        }}
                      >
                        Remove all volunteer experience entries below to change this.
                      </p>
                    )}
                  </div>
                </ProfileQuestion>

                {effectiveHasVolunteerExp && (
                  <div ref={volunteerSectionRef}>
                    <ProfileQuestion
                      question="Add your volunteer experience."
                      onSkip={() => {
                        setProfileData((d) => ({ ...d, has_volunteer_experience: false }));
                        setVolunteerRows([]);
                        setShowVolunteerRowErrors(false);
                        setErrors((er) => ({ ...er, volunteering_exp: undefined }));
                        advance(STATE.SHIRT_SIZE);
                      }}
                      onNext={() => {
                        if (!validateVolunteerRows()) return;
                        setShowVolunteerRowErrors(false);
                        advance(STATE.SHIRT_SIZE);
                      }}
                      isActive={state === STATE.VOLUNTEERING_EXP}
                    >
                      <VolunteerExperienceSpreadsheet
                        mode="edit"
                        rows={volunteerRows}
                        onChange={(rows) => {
                          setVolunteerRows(rows);
                          setErrors((er) => ({ ...er, volunteering_exp: undefined }));
                        }}
                        showErrors={showVolunteerRowErrors}
                        events={events}
                      />
                      {errors.volunteering_exp && (
                        <p
                          style={{
                            fontFamily: "var(--font-sans)",
                            fontSize: "13px",
                            color: "var(--color-danger)",
                            marginTop: "6px",
                          }}
                        >
                          {errors.volunteering_exp}
                        </p>
                      )}
                    </ProfileQuestion>
                  </div>
                )}
              </ProfileCard>
            )}

            {state >= STATE.SHIRT_SIZE && (
              <ProfileCard>
                <ProfileQuestion
                  question="What is your shirt size?"
                  required
                  isActive={state === STATE.SHIRT_SIZE}
                >
                  <ShirtSizeField
                    value={profileData.shirt_size}
                    onChange={(v) => {
                      setProfileData((d) => ({ ...d, shirt_size: v }));
                      if (state === STATE.SHIRT_SIZE) advance(STATE.DIETARY_RESTRICTIONS);
                    }}
                  />
                </ProfileQuestion>

                {state >= STATE.DIETARY_RESTRICTIONS && (
                  <ProfileQuestion
                    question="Do you have any dietary restrictions?"
                    required
                    isActive={state === STATE.DIETARY_RESTRICTIONS}
                  >
                    <YesNoField
                      value={hasDietary}
                      onChange={(val) => {
                        setHasDietary(val);
                        setProfileData((d) => ({ ...d, dietary_restriction: val ? "" : "None" }));
                        if (state >= STATE.COMPLETE) return;
                        setState(val ? STATE.DIETARY_TEXT : STATE.COMPLETE);
                      }}
                    />
                  </ProfileQuestion>
                )}

                {state >= STATE.DIETARY_TEXT && hasDietary && (
                  <ProfileQuestion
                    question="List your dietary restrictions."
                    required
                    onNext={() => nextStep(["dietary_restriction"], STATE.COMPLETE)}
                    isActive={state === STATE.DIETARY_TEXT}
                  >
                    <div data-field="dietary_restriction">
                      <DietaryRestrictionField
                        value={profileData.dietary_restriction}
                        error={errors.dietary_restriction}
                        onChange={(v) => {
                          setProfileData((d) => ({ ...d, dietary_restriction: v }));
                          setErrors((er) => ({ ...er, dietary_restriction: undefined }));
                        }}
                      />
                    </div>
                  </ProfileQuestion>
                )}
              </ProfileCard>
            )}

            <div style={{ marginTop: "10px" }}>
              <Button
                type="submit"
                variant="primary"
                size="lg"
                disabled={state < STATE.COMPLETE}
                loading={loading}
                fullWidth
              >
                Complete
              </Button>
            </div>

            <div>
              {errors.form && (
                <p
                  style={{
                    fontFamily: "var(--font-sans)",
                    fontSize: "14px",
                    color: "var(--color-danger)",
                  }}
                >
                  {errors.form}
                </p>
              )}
            </div>
          </form>
          {confirmingDateOfBirth && (
            <ConfirmDateOfBirthModal
              value={confirmingDateOfBirth}
              onConfirm={async () => {
                setConfirmedDateOfBirth(confirmingDateOfBirth);
                await saveDateOfBirth(confirmingDateOfBirth);
              }}
              onClose={() => setConfirmingDateOfBirth(null)}
            />
          )}
        </div>
      </div>
    </div>
  );
}
