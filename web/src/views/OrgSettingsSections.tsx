import { useDialog } from "../lib/useDialog";
/** Settings org, second slice (issue #46): members, the member's own digest
 *  subscription, and public share links. Rendered by OrgSettingsView. */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { CopyButton, FIELD, Panel, PRIMARY_BUTTON } from "../components/widgets";
import {
  addMember,
  apiFetch,
  createCheckout,
  createPortal,
  formatMoney,
  getBilling,
  getUsage,
  getDigestPref,
  listMembers,
  listShares,
  mintShare,
  revokeShare,
  setDigestPref,
  unsubscribeDigest,
  type BillingInterval,
  type DigestPref,
  type MintedShare,
  type Role,
} from "../lib/api";
import { redirectTo } from "../lib/redirect";
import { useDashboard } from "../lib/state";

const CHIP =
  "rounded-full border border-line px-2 py-0.5 text-[11px] font-semibold uppercase text-ink-soft";

const ROLES: Role[] = ["viewer", "admin", "owner"];
const CADENCES: DigestPref["cadence"][] = ["weekly", "monthly"];
const DIGEST_LANGUAGES: DigestPref["language"][] = ["fr", "en", "es"];

export function UsageSection({ orgId }: { orgId: string }) {
  const { t, i18n } = useTranslation();
  const usage = useQuery({
    queryKey: ["usage", orgId],
    queryFn: () => getUsage(orgId),
    refetchInterval: 60_000,
  });
  const data = usage.data;
  if (!data) return null;
  const pct = data.pct;
  return (
    <Panel title={t("settings.usage")}>
      <div className="flex flex-wrap items-baseline gap-3">
        <span className={CHIP}>{data.plan_name ?? data.plan_slug}</span>
        <span className="tnum text-sm">
          {data.used.toLocaleString(i18n.language)}
          {data.monthly_events !== null && ` / ${data.monthly_events.toLocaleString(i18n.language)}`}
        </span>
        <span className="text-xs text-ink-soft">{t("settings.usageEvents")}</span>
        {pct !== null && (
          <span className={`tnum text-xs font-semibold ${pct >= 80 ? "text-down" : "text-ink-soft"}`}>
            {pct} %
          </span>
        )}
      </div>
      {pct !== null ? (
        <div className="mt-2 h-2 rounded-full bg-line">
          <div
            className={`h-2 rounded-full ${pct >= 80 ? "bg-down" : "bg-flame"}`}
            style={{ width: `${Math.min(100, pct)}%` }}
          />
        </div>
      ) : (
        <p className="mt-2 text-xs text-ink-soft">{t("settings.usageUnlimited")}</p>
      )}
    </Panel>
  );
}

export function BillingSection({ orgId }: { orgId: string }) {
  const { t, i18n } = useTranslation();
  const [interval, setInterval] = useState<BillingInterval>("month");
  const billing = useQuery({
    queryKey: ["billing", orgId],
    queryFn: () => getBilling(orgId),
  });
  const checkout = useMutation({
    mutationFn: (planSlug: string) => createCheckout(orgId, planSlug, interval),
    onSuccess: ({ url }) => redirectTo(url),
  });
  const portal = useMutation({
    mutationFn: () => createPortal(orgId),
    onSuccess: ({ url }) => redirectTo(url),
  });

  const data = billing.data;
  if (!data?.enabled) return null; // keyless instance: billing stays invisible

  const upgrades = data.plans.filter((p) => p.subscribable && p.slug !== data.plan_slug);
  // the annual toggle only shows if at least one upgrade offers an annual price
  const annualOffered = upgrades.some((p) => p.annual_subscribable);

  return (
    <Panel title={t("settings.billing")}>
      {annualOffered && (
        <div className="mb-3 flex items-center gap-1" role="group" aria-label={t("settings.billingInterval")}>
          {(["month", "year"] as const).map((option) => (
            <button
              key={option}
              onClick={() => setInterval(option)}
              aria-pressed={interval === option}
              className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                interval === option ? "bg-flame text-white" : "text-ink-soft hover:bg-flame-soft"
              }`}
            >
              {t(`settings.interval.${option}`)}
            </button>
          ))}
          {interval === "year" && (
            <span className="ml-1 text-xs font-semibold text-flame">{t("settings.annualSave")}</span>
          )}
        </div>
      )}
      <ul className="divide-y divide-line/60">
        {upgrades.map((plan) => {
          // annual chosen but this plan has monthly only → bill it monthly
          const effective = interval === "year" && plan.annual_subscribable ? "year" : "month";
          // amount is whatever Stripe says — never hardcoded here
          const cents = effective === "year" ? plan.amount_cents_annual : plan.amount_cents;
          const price = formatMoney(cents, plan.currency);
          return (
            <li key={plan.slug} className="flex items-center gap-3 py-2 text-sm">
              <span className={CHIP}>{plan.name}</span>
              {price && (
                <span className="tnum whitespace-nowrap font-semibold">
                  {price}
                  <span className="text-xs font-normal text-ink-soft">
                    {" "}
                    {t(`settings.per.${effective}`)}
                  </span>
                </span>
              )}
              <span className="min-w-0 flex-1 text-ink-soft">
                {plan.monthly_events !== null
                  ? t("settings.planQuota", { quota: plan.monthly_events.toLocaleString(i18n.language) })
                  : t("settings.usageUnlimited")}
              </span>
              <button onClick={() => checkout.mutate(plan.slug)} className={PRIMARY_BUTTON}>
                {t("settings.subscribe", { plan: plan.name })}
              </button>
            </li>
          );
        })}
        {upgrades.length === 0 && (
          <li className="py-3 text-sm text-ink-soft">{t("settings.noUpgrades")}</li>
        )}
      </ul>
      {data.has_customer && (
        <button
          onClick={() => portal.mutate()}
          className="mt-3 rounded-md border border-line px-3 py-1.5 text-sm text-ink-soft hover:border-flame hover:text-flame"
        >
          {t("settings.manageSubscription")}
        </button>
      )}
      {(checkout.isError || portal.isError) && (
        <p className="mt-2 text-xs text-down">{t("common.error")}</p>
      )}
    </Panel>
  );
}

export function MembersSection({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const { canManage, me } = useDashboard();
  const [role, setRole] = useState<Role>("viewer");

  const members = useQuery({
    queryKey: ["members", orgId],
    queryFn: () => listMembers(orgId),
  });

  const invite = useMutation({
    mutationFn: () => addMember(orgId, { email, role }),
    onSuccess: () => {
      setEmail("");
      void queryClient.invalidateQueries({ queryKey: ["members", orgId] });
    },
  });

  const remove = useMutation({
    mutationFn: (id: string) => apiFetch(`/api/v1/orgs/${orgId}/members/${id}`, { method: "DELETE" }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["members", orgId] }),
  });
  return (
    <Panel title={t("settings.members")}>
      <ul className="divide-y divide-line/60">
        {(members.data ?? []).map((member) => (
          <li key={member.user_id} className="flex items-center gap-3 py-2">
            <span className="min-w-0 flex-1 truncate text-sm">{member.email}</span>
            {member.name && (
              <span className="truncate text-xs text-ink-soft">{member.name}</span>
            )}
            <span className={CHIP}>{t(`settings.role.${member.role}`)}</span>
            {canManage && <button disabled={remove.isPending} className="text-down"
              onClick={() => { if (window.confirm(t("common.confirmDelete") + " " + member.email)) remove.mutate(member.user_id); }}>
              {t("settings.revoke")}</button>}
          </li>
        ))}
      </ul>
      {canManage && <form
        className="mt-3 flex flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          invite.mutate();
        }}
      >
        <input
          type="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          placeholder={t("settings.memberEmail")}
          aria-label={t("settings.memberEmail")}
          className={`min-w-0 flex-1 ${FIELD}`}
        />
        <select
          value={role}
          onChange={(event) => setRole(event.target.value as Role)}
          aria-label={t("settings.memberRole")}
          className={FIELD}
        >
          {ROLES.filter(option => option !== "owner" || me?.orgs.some(org => org.org_id === orgId && org.role === "owner")).map((option) => (
            <option key={option} value={option}>
              {t(`settings.role.${option}`)}
            </option>
          ))}
        </select>
        <button type="submit" disabled={invite.isPending || email.trim() === ""} className={PRIMARY_BUTTON}>
          {t("settings.invite")}
        </button>
      </form>}
      {invite.isError && (
        <p className="mt-2 text-xs text-down">{t("settings.inviteFailed")}</p>
      )}
      {remove.isError && <p role="alert">{t("common.error")}</p>}
    </Panel>
  );
}

export function DigestSection({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [cadence, setCadence] = useState<DigestPref["cadence"]>("weekly");
  const [language, setLanguage] = useState<DigestPref["language"]>("fr");

  const pref = useQuery({
    queryKey: ["digest", orgId],
    queryFn: () => getDigestPref(orgId),
  });

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ["digest", orgId] });
  const save = useMutation({
    mutationFn: () => setDigestPref(orgId, { cadence, language }),
    onSuccess: invalidate,
  });
  const unsubscribe = useMutation({
    mutationFn: () => unsubscribeDigest(orgId),
    onSuccess: invalidate,
  });

  const subscribed = pref.data != null;

  return (
    <Panel title={t("settings.digest")}>
      <p className="text-sm text-ink-soft">
        {subscribed
          ? t("settings.digestActive", {
              cadence: t(`settings.cadence.${pref.data?.cadence}`),
              language: pref.data?.language.toUpperCase(),
            })
          : t("settings.digestOff")}
      </p>
      <form
        className="mt-3 flex flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        <select
          value={cadence}
          onChange={(event) => setCadence(event.target.value as DigestPref["cadence"])}
          aria-label={t("settings.digestCadence")}
          className={FIELD}
        >
          {CADENCES.map((option) => (
            <option key={option} value={option}>
              {t(`settings.cadence.${option}`)}
            </option>
          ))}
        </select>
        <select
          value={language}
          onChange={(event) => setLanguage(event.target.value as DigestPref["language"])}
          aria-label={t("settings.digestLanguage")}
          className={FIELD}
        >
          {DIGEST_LANGUAGES.map((option) => (
            <option key={option} value={option}>
              {option.toUpperCase()}
            </option>
          ))}
        </select>
        <button type="submit" className={PRIMARY_BUTTON}>
          {t("settings.digestSubscribe")}
        </button>
        {subscribed && (
          <button
            type="button"
            onClick={() => unsubscribe.mutate()}
            className="rounded-md border border-line px-3 py-1.5 text-sm text-ink-soft hover:border-down hover:text-down"
          >
            {t("settings.digestUnsubscribe")}
          </button>
        )}
      </form>
    </Panel>
  );
}

/** The full URL is copyable here and never again (the server keeps a hash). */
function ShareLinkModal({ share, onClose }: { share: MintedShare; onClose: () => void }) {
  const { t } = useTranslation();
  const dialog = useDialog(true, onClose);
  const url = `${window.location.origin}${share.public_path}`;
  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-ink/40 px-4">
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        tabIndex={-1}
        aria-label={t("settings.shareModalTitle")}
        className="w-full max-w-lg rounded-lg border border-line bg-surface-raised p-5 shadow-xl"
      >
        <h2 className="font-display text-base font-bold">{t("settings.shareModalTitle")}</h2>
        <p className="mt-1 text-sm text-down">{t("settings.shareModalWarning")}</p>
        <div className="mt-3 flex items-center gap-2">
          <code className="tnum min-w-0 flex-1 break-all rounded-md border border-line bg-paper px-2 py-1.5 text-xs">
            {url}
          </code>
          <CopyButton text={url} label={t("settings.copyLink")} />
        </div>
        <div className="mt-4 text-right">
          <button onClick={onClose} className={PRIMARY_BUTTON}>
            {t("settings.close")}
          </button>
        </div>
      </div>
    </div>
  );
}

export function SharesSection() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const { projects } = useDashboard();
  const [projectId, setProjectId] = useState<string>("");
  const [minted, setMinted] = useState<MintedShare | null>(null);

  const effectiveProject = projectId || projects[0]?.id || "";

  const shares = useQuery({
    queryKey: ["shares", effectiveProject],
    queryFn: () => listShares(effectiveProject),
    enabled: effectiveProject !== "",
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["shares", effectiveProject] });

  const mint = useMutation({
    mutationFn: () => mintShare(effectiveProject),
    onSuccess: (share) => {
      setMinted(share);
      invalidate();
    },
  });

  const revoke = useMutation({ mutationFn: revokeShare, onSuccess: invalidate });

  return (
    <Panel
      title={t("settings.shares")}
      actions={
        <select
          value={effectiveProject}
          onChange={(event) => setProjectId(event.target.value)}
          aria-label={t("common.project")}
          className={FIELD}
        >
          {projects.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
            </option>
          ))}
        </select>
      }
    >
      <ul className="divide-y divide-line/60">
        {(shares.data ?? []).map((share) => (
          <li key={share.id} className="flex items-center gap-3 py-2">
            <span className="tnum text-xs text-ink-soft">
              {new Date(share.created_at).toLocaleDateString(i18n.language)}
            </span>
            <code className="tnum min-w-0 flex-1 truncate text-xs">{share.id}</code>
            {share.revoked ? (
              <span className="text-xs font-semibold text-down">{t("settings.revoked")}</span>
            ) : (
              <button
                onClick={() => { if (window.confirm(t("common.confirmDelete"))) revoke.mutate(share.id); }}
                className="rounded-md border border-line px-2 py-1 text-xs font-medium text-ink-soft hover:border-down hover:text-down"
              >
                {t("settings.revoke")}
              </button>
            )}
          </li>
        ))}
        {shares.data && shares.data.length === 0 && (
          <li className="py-3 text-sm text-ink-soft">{t("settings.noShares")}</li>
        )}
      </ul>
      <div className="mt-3">
        <button
          onClick={() => mint.mutate()}
          disabled={effectiveProject === ""}
          className={PRIMARY_BUTTON}
        >
          {t("settings.createShare")}
        </button>
      </div>
      {minted && <ShareLinkModal share={minted} onClose={() => setMinted(null)} />}
    </Panel>
  );
}
