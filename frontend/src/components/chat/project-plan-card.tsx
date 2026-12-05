"use client";

import { AnimatePresence, motion } from "framer-motion";
import {
  Check,
  ChevronDown,
  Flag,
  ListChecks,
  LoaderCircle,
  MessageSquareText,
  PencilLine,
  RotateCcw,
  Undo2,
  WandSparkles,
  X,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { formatShortDate } from "@/lib/format";
import { type ProjectPlan, type ProjectTask, taskDependencies } from "@/lib/types";

type OnDependenciesChange = (step: number, dependsOn: number[]) => void;
type OnReplan = (step: number, feedback: string, signal: AbortSignal) => Promise<void>;
type OnRestore = (task: ProjectTask) => void;

/** Same limit as the backend (MAX_FEEDBACK in destrava/agents/planejador.py). */
const MAX_FEEDBACK = 1000;

const sameSteps = (a: number[], b: number[]) => a.length === b.length && a.every((step, i) => step === b[i]);

/** Where the "Replanejar" flow of one step is: comment form, request on the way, or an error. */
type ReplanState =
  | { step: number; phase: "form"; feedback: string; error?: string }
  | { step: number; phase: "loading"; feedback: string };

/**
 * Inline card for a project plan returned by the backend planner.
 *
 * While the plan waits for "Sim" (`onDependenciesChange` given), each step shows a
 * "Depende de" row with one button per earlier step, pre-selected with the planner's
 * guess. Steps without dependencies can be scheduled in any order.
 *
 * With `onReplan`, each step also has "Replanejar": the user says what was not good, the
 * planner writes a new version of that step and it replaces the old one ("Desfazer" puts the
 * old one back). Only one step is replanned at a time, and "Cancelar" is always there.
 */
export function ProjectPlanCard({
  plan,
  onDependenciesChange,
  onReplan,
  onRestore,
}: {
  plan: ProjectPlan;
  onDependenciesChange?: OnDependenciesChange;
  onReplan?: OnReplan;
  onRestore?: OnRestore;
}) {
  const total = plan.tasks.reduce((sum, task) => sum + task.storyPoints, 0);
  const max = Math.max(...plan.tasks.map((task) => task.storyPoints), 1);
  const editable = Boolean(onDependenciesChange);
  const edited = plan.tasks.some(
    (task) => task.suggestedDependsOn && !sameSteps(taskDependencies(task), task.suggestedDependsOn),
  );

  const [replan, setReplan] = useState<ReplanState | null>(null);
  /** Steps replanned on this card -> the version before, for "Desfazer". */
  const [previous, setPrevious] = useState<Record<number, ProjectTask>>({});
  const controller = useRef<AbortController | null>(null);
  const loading = replan?.phase === "loading";

  // Leaving the chat (or the card) mid-request drops it.
  useEffect(() => () => controller.current?.abort(), []);

  function restoreSuggestion() {
    for (const task of plan.tasks) {
      if (task.suggestedDependsOn && !sameSteps(taskDependencies(task), task.suggestedDependsOn)) {
        onDependenciesChange?.(task.step, task.suggestedDependsOn);
      }
    }
  }

  async function sendReplan(step: number, feedback: string) {
    if (!onReplan || !feedback.trim()) return;
    const before = plan.tasks.find((task) => task.step === step);
    const request = new AbortController();
    controller.current = request;
    setReplan({ step, phase: "loading", feedback });
    try {
      await onReplan(step, feedback, request.signal);
      if (request.signal.aborted) {
        // "Cancelar" while waiting: back to the comment, nothing changed.
        setReplan({ step, phase: "form", feedback });
        return;
      }
      // The first version stays as the one "Desfazer" goes back to.
      if (before) setPrevious((current) => ({ [step]: before, ...current }));
      setReplan(null);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Não consegui replanejar a etapa agora.";
      setReplan({ step, phase: "form", feedback, error: message });
    } finally {
      if (controller.current === request) controller.current = null;
    }
  }

  function undo(step: number) {
    const before = previous[step];
    if (!before || !onRestore) return;
    onRestore(before);
    setPrevious((current) => {
      const rest = { ...current };
      delete rest[step];
      return rest;
    });
  }

  return (
    <motion.article
      initial={{ opacity: 0, y: 12, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label={`Plano do projeto em ${plan.tasks.length} etapas`}
      aria-busy={loading || undefined}
      className="relative w-full max-w-xl overflow-hidden rounded-2xl border border-purple-500/25 bg-ink-900/80 shadow-[0_10px_40px_-20px_rgb(189_147_249/0.7)] backdrop-blur"
    >
      <span
        aria-hidden="true"
        className="absolute inset-y-0 left-0 w-1 bg-gradient-to-b from-violet-400 to-violet-700"
      />
      <header
        data-tutorial="plan"
        className="flex items-center gap-3 border-b border-purple-500/15 py-3.5 pr-4 pl-5"
      >
        <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-violet-600/20 text-violet-300">
          <ListChecks className="size-4.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate font-display font-semibold">Plano do projeto</p>
          <p className="flex items-center gap-1 text-xs text-muted">
            <Flag className="size-3" aria-hidden="true" />
            Prazo {formatShortDate(`${plan.deadline}T12:00:00`)}
            <span aria-hidden="true"> · </span>
            {plan.tasks.length} etapas
          </p>
        </div>
        <div className="shrink-0 text-right">
          <p className="font-display text-lg leading-none font-semibold tabular-nums text-violet-200">
            {total}
          </p>
          <p className="text-[0.68rem] text-muted">story points</p>
        </div>
      </header>
      {editable && (
        <div className="border-b border-purple-500/10 py-3 pr-4 pl-5">
          <div className="flex items-start gap-3 rounded-xl border border-violet-400/40 bg-violet-600/15 p-3">
            <PencilLine className="mt-0.5 size-4 shrink-0 text-violet-200" aria-hidden="true" />
            <div className="min-w-0 flex-1 text-xs text-slate-300">
              <p className="text-sm font-medium text-white">Você pode ajustar o plano</p>
              <p className="mt-0.5">
                Clique nos números em <strong className="text-violet-100">Depende de</strong> para marcar ou
                desmarcar o que precisa ficar pronto antes. Etapas sem dependência podem ser feitas em qualquer
                ordem, e eu encaixo onde couber na agenda.
                {onReplan && (
                  <>
                    {" "}
                    Se uma etapa não ficou boa, clique em <strong className="text-violet-100">Replanejar</strong> e
                    diga o que mudar.
                  </>
                )}
              </p>
            </div>
            {edited && (
              <button
                type="button"
                onClick={restoreSuggestion}
                disabled={loading}
                className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-violet-200 transition hover:bg-violet-600/25 hover:text-white disabled:pointer-events-none disabled:opacity-40"
              >
                <RotateCcw className="size-3" aria-hidden="true" />
                Sugestão da IA
              </button>
            )}
          </div>
        </div>
      )}
      <ol className="divide-y divide-purple-500/10">
        {plan.tasks.map((task) => (
          <TaskRow
            key={task.step}
            task={task}
            max={max}
            earlier={plan.tasks.filter((other) => other.step < task.step)}
            editable={editable}
            onDependenciesChange={loading ? undefined : onDependenciesChange}
            canReplan={Boolean(onReplan)}
            replan={replan?.step === task.step ? replan : null}
            replanLocked={replan !== null && replan.step !== task.step}
            replanned={task.step in previous}
            onOpenReplan={() => setReplan({ step: task.step, phase: "form", feedback: "" })}
            onFeedbackChange={(feedback) => setReplan({ step: task.step, phase: "form", feedback })}
            onSendReplan={(feedback) => void sendReplan(task.step, feedback)}
            onCancelReplan={() => {
              if (loading) controller.current?.abort();
              else setReplan(null);
            }}
            onUndo={onRestore && task.step in previous && !replan ? () => undo(task.step) : undefined}
          />
        ))}
      </ol>
    </motion.article>
  );
}

function TaskRow({
  task,
  max,
  earlier,
  editable,
  onDependenciesChange,
  canReplan,
  replan,
  replanLocked,
  replanned,
  onOpenReplan,
  onFeedbackChange,
  onSendReplan,
  onCancelReplan,
  onUndo,
}: {
  task: ProjectTask;
  max: number;
  earlier: ProjectTask[];
  /** The plan still waits for "Sim": "Depende de" is shown as buttons. */
  editable: boolean;
  /** Undefined while a step is being replanned: the buttons are read-only then. */
  onDependenciesChange?: OnDependenciesChange;
  /** The plan still waits for "Sim": the step has the "Replanejar" button. */
  canReplan: boolean;
  /** The replan flow of this step, when it is open. */
  replan: ReplanState | null;
  /** Another step is being replanned: this button waits. */
  replanLocked: boolean;
  /** This step was replanned on this card: shows "Atualizada". */
  replanned: boolean;
  onOpenReplan: () => void;
  onFeedbackChange: (feedback: string) => void;
  onSendReplan: (feedback: string) => void;
  onCancelReplan: () => void;
  onUndo?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const dependsOn = taskDependencies(task);
  const titleOf = (step: number) => earlier.find((other) => other.step === step)?.title;
  const active = replan !== null;

  function toggle(step: number) {
    const next = dependsOn.includes(step) ? dependsOn.filter((s) => s !== step) : [...dependsOn, step];
    onDependenciesChange?.(task.step, next.sort((a, b) => a - b));
  }

  return (
    <li
      className={`transition-colors ${
        active ? "bg-violet-600/10" : replanned ? "bg-emerald-500/[0.06]" : ""
      }`}
    >
      <div className="relative">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          aria-controls={detailsId}
          className="flex w-full items-center gap-3 py-2.5 pr-3 pl-5 text-left transition-colors hover:bg-violet-600/10"
        >
          <span
            className={`grid size-6 shrink-0 place-items-center rounded-md text-xs font-semibold tabular-nums ${
              replanned && !active ? "bg-emerald-500/20 text-emerald-200" : "bg-violet-600/20 text-violet-200"
            }`}
          >
            {task.step}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium text-white">{task.title}</span>
            <span className="mt-1 block h-1 overflow-hidden rounded-full bg-violet-950/70" aria-hidden="true">
              <span
                className="block h-full rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-400"
                style={{ width: `${(task.storyPoints / max) * 100}%` }}
              />
            </span>
          </span>
          {replanned && !active && (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[0.62rem] font-medium text-emerald-300">
              <Check className="size-3" aria-hidden="true" />
              Atualizada
            </span>
          )}
          <span className="shrink-0 rounded-full bg-violet-500/10 px-2 py-0.5 text-[0.68rem] font-medium text-violet-200 tabular-nums">
            {task.storyPoints} SP
          </span>
          {/* Room for "Replanejar", which sits on top of the row (a button cannot hold another). */}
          {canReplan && <span className="w-[6.25rem] shrink-0" aria-hidden="true" />}
          <ChevronDown
            className={`size-4 shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`}
            aria-hidden="true"
          />
        </button>

        {canReplan && (
          <button
            type="button"
            onClick={onOpenReplan}
            disabled={active || replanLocked}
            aria-label={`Replanejar a etapa ${task.step}: ${task.title}`}
            aria-expanded={active}
            className={`absolute top-1/2 right-10 inline-flex h-7 w-[6.25rem] -translate-y-1/2 items-center justify-center gap-1 rounded-md border text-[0.72rem] font-medium transition ${
              active
                ? "border-violet-400/70 bg-violet-600/30 text-white"
                : "border-transparent text-violet-300 hover:bg-violet-600/20 hover:text-white disabled:opacity-40"
            } disabled:pointer-events-none`}
          >
            <WandSparkles className="size-3.5" aria-hidden="true" />
            Replanejar
          </button>
        )}
      </div>

      {editable ? (
        <DependencyRow
          step={task.step}
          earlier={earlier}
          dependsOn={dependsOn}
          onToggle={onDependenciesChange ? toggle : undefined}
        />
      ) : null}

      {replan?.phase === "form" && (
        <ReplanForm
          step={task.step}
          feedback={replan.feedback}
          error={replan.error}
          onChange={onFeedbackChange}
          onSend={() => onSendReplan(replan.feedback)}
          onCancel={onCancelReplan}
        />
      )}

      {replan?.phase === "loading" && (
        <div className="pr-4 pb-3.5 pl-14">
          <div
            role="status"
            className="flex items-center gap-3 rounded-xl border border-violet-400/30 bg-ink-950/60 p-3"
          >
            <LoaderCircle className="size-4 shrink-0 animate-spin text-violet-300" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium text-white">Replanejando a etapa {task.step}…</p>
              <p className="truncate text-xs text-slate-400">“{replan.feedback}”</p>
            </div>
            <button
              type="button"
              onClick={onCancelReplan}
              className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-3 text-xs font-medium text-muted transition hover:bg-white/8 hover:text-white"
            >
              <X className="size-3.5" aria-hidden="true" />
              Cancelar
            </button>
          </div>
        </div>
      )}

      {onUndo && (
        <div className="flex items-center gap-2 pr-4 pb-3 pl-14 text-xs text-slate-400">
          <span>Replanejada com o seu comentário.</span>
          <button
            type="button"
            onClick={onUndo}
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-violet-200 transition hover:bg-violet-600/25 hover:text-white"
          >
            <Undo2 className="size-3" aria-hidden="true" />
            Desfazer
          </button>
        </div>
      )}

      <AnimatePresence initial={false}>
        {open && (
          <motion.dl
            id={detailsId}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="space-y-2 overflow-hidden pr-4 pb-3 pl-14 text-sm"
          >
            <Detail label="Objetivo" value={task.goal} />
            <Detail label="Entregáveis" value={task.deliverables} />
            <Detail label="Demonstração" value={task.demo} />
            {!editable && (
              <Detail
                label="Depende de"
                value={
                  dependsOn.length > 0
                    ? dependsOn.map((step) => `Etapa ${step}${titleOf(step) ? ` (${titleOf(step)})` : ""}`).join(", ")
                    : "Nenhuma etapa: pode ser feita em qualquer ordem"
                }
              />
            )}
          </motion.dl>
        )}
      </AnimatePresence>
    </li>
  );
}

/** "Depende de": one button per earlier step. Without `onToggle` (a step is being replanned) it is read-only. */
function DependencyRow({
  step,
  earlier,
  dependsOn,
  onToggle,
}: {
  step: number;
  earlier: ProjectTask[];
  dependsOn: number[];
  onToggle?: (step: number) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 pr-4 pb-2.5 pl-14 text-xs">
      <span className="mr-0.5 inline-flex items-center gap-1 text-slate-300">
        <PencilLine className="size-3 text-violet-300" aria-hidden="true" />
        Depende de:
      </span>
      {earlier.length === 0 ? (
        <span className="text-slate-500">nenhuma etapa (é a primeira)</span>
      ) : (
        <div role="group" aria-label={`Etapas de que a etapa ${step} depende`} className="contents">
          {earlier.map((other) => {
            const selected = dependsOn.includes(other.step);
            return (
              <button
                key={other.step}
                type="button"
                aria-pressed={selected}
                disabled={!onToggle}
                aria-label={`Etapa ${other.step}: ${other.title}`}
                title={`${selected ? "Clique para desmarcar" : "Clique para marcar"}: ${other.title}`}
                onClick={() => onToggle?.(other.step)}
                className={`inline-flex h-7 min-w-7 cursor-pointer items-center justify-center gap-0.5 rounded-md border px-1.5 text-[0.72rem] font-semibold tabular-nums transition disabled:cursor-default disabled:opacity-60 ${
                  selected
                    ? "border-violet-400/80 bg-violet-600/45 text-white hover:bg-violet-600/60"
                    : "border-dashed border-violet-300/40 bg-transparent text-slate-300 hover:border-solid hover:border-violet-400/70 hover:bg-violet-600/15 hover:text-white"
                }`}
              >
                {selected && <Check className="size-3" aria-hidden="true" />}
                {other.step}
              </button>
            );
          })}
          {dependsOn.length === 0 && <span className="ml-1 text-emerald-300/80">pode ser feita em qualquer ordem</span>}
        </div>
      )}
    </div>
  );
}

/** "O que não ficou bom nesta etapa?": the comment the planner gets with the step. */
function ReplanForm({
  step,
  feedback,
  error,
  onChange,
  onSend,
  onCancel,
}: {
  step: number;
  feedback: string;
  error?: string;
  onChange: (feedback: string) => void;
  onSend: () => void;
  onCancel: () => void;
}) {
  const fieldId = useId();
  const errorId = useId();
  const empty = !feedback.trim();

  return (
    <form
      className="pr-4 pb-3.5 pl-14"
      onSubmit={(event) => {
        event.preventDefault();
        if (!empty) onSend();
      }}
    >
      <div className="rounded-xl border border-violet-400/40 bg-ink-950/60 p-3">
        <label htmlFor={fieldId} className="mb-1.5 flex items-center gap-1.5 text-sm font-medium text-white">
          <MessageSquareText className="size-4 text-violet-300" aria-hidden="true" />
          O que não ficou bom na etapa {step}?
        </label>
        <textarea
          id={fieldId}
          rows={2}
          autoFocus
          maxLength={MAX_FEEDBACK}
          value={feedback}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") onCancel();
            // Ctrl/Cmd + Enter sends; Enter alone breaks the line.
            if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !empty) {
              event.preventDefault();
              onSend();
            }
          }}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? errorId : undefined}
          placeholder="Ex.: ficou grande demais, deixe só o cadastro"
          className="field resize-none"
        />
        {error && (
          <p id={errorId} role="alert" className="mt-1.5 text-xs text-red-300">
            {error}
          </p>
        )}
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
          <p className="text-[0.7rem] text-slate-500">Só esta etapa muda. As outras continuam iguais.</p>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onCancel}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-xs font-medium text-muted transition hover:bg-white/8 hover:text-white"
            >
              <X className="size-3.5" aria-hidden="true" />
              Cancelar
            </button>
            <button
              type="submit"
              disabled={empty}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-gradient-to-b from-violet-400 to-violet-500 px-3 text-xs font-medium text-ink-950 shadow-[0_8px_30px_-8px_rgb(189_147_249/0.8)] transition hover:from-violet-300 hover:to-violet-400 disabled:pointer-events-none disabled:opacity-45"
            >
              <WandSparkles className="size-3.5" aria-hidden="true" />
              Replanejar
            </button>
          </div>
        </div>
      </div>
    </form>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-[0.68rem] font-medium tracking-wide text-violet-300/80 uppercase">{label}</dt>
      <dd className="mt-0.5 text-slate-300">{value}</dd>
    </div>
  );
}
