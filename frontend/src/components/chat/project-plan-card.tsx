"use client";

import { AnimatePresence, motion } from "framer-motion";
import { ChevronDown, Flag, ListChecks, RotateCcw } from "lucide-react";
import { useId, useState } from "react";
import { formatShortDate } from "@/lib/format";
import { type ProjectPlan, type ProjectTask, taskDependencies } from "@/lib/types";

type OnDependenciesChange = (step: number, dependsOn: number[]) => void;

const sameSteps = (a: number[], b: number[]) => a.length === b.length && a.every((step, i) => step === b[i]);

/**
 * Inline card for a project plan returned by the backend planner.
 *
 * While the plan waits for "Sim" (`onDependenciesChange` given), each step shows a
 * "Depende de" row with one button per earlier step, pre-selected with the planner's
 * guess. Steps without dependencies can be scheduled in any order.
 */
export function ProjectPlanCard({
  plan,
  onDependenciesChange,
}: {
  plan: ProjectPlan;
  onDependenciesChange?: OnDependenciesChange;
}) {
  const total = plan.tasks.reduce((sum, task) => sum + task.storyPoints, 0);
  const max = Math.max(...plan.tasks.map((task) => task.storyPoints), 1);
  const editable = Boolean(onDependenciesChange);
  const edited = plan.tasks.some(
    (task) => task.suggestedDependsOn && !sameSteps(taskDependencies(task), task.suggestedDependsOn),
  );

  function restoreSuggestion() {
    for (const task of plan.tasks) {
      if (task.suggestedDependsOn && !sameSteps(taskDependencies(task), task.suggestedDependsOn)) {
        onDependenciesChange?.(task.step, task.suggestedDependsOn);
      }
    }
  }

  return (
    <motion.article
      initial={{ opacity: 0, y: 12, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label={`Plano do projeto em ${plan.tasks.length} etapas`}
      className="relative w-full max-w-xl overflow-hidden rounded-2xl border border-purple-500/25 bg-ink-900/80 shadow-[0_10px_40px_-20px_rgb(189_147_249/0.7)] backdrop-blur"
    >
      <span
        aria-hidden="true"
        className="absolute inset-y-0 left-0 w-1 bg-gradient-to-b from-violet-400 to-violet-700"
      />
      <header className="flex items-center gap-3 border-b border-purple-500/15 py-3.5 pr-4 pl-5">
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
        <div className="flex items-start gap-3 border-b border-purple-500/10 py-2.5 pr-4 pl-5 text-xs text-slate-400">
          <p className="flex-1">
            Marque de quais etapas cada uma depende. As que não dependem de outra podem ser feitas em
            qualquer ordem, e eu encaixo onde couber na agenda.
          </p>
          {edited && (
            <button
              type="button"
              onClick={restoreSuggestion}
              className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-violet-300 transition hover:bg-violet-600/15 hover:text-violet-100"
            >
              <RotateCcw className="size-3" aria-hidden="true" />
              Sugestão da IA
            </button>
          )}
        </div>
      )}
      <ol className="divide-y divide-purple-500/10">
        {plan.tasks.map((task) => (
          <TaskRow
            key={task.step}
            task={task}
            max={max}
            earlier={plan.tasks.filter((other) => other.step < task.step)}
            onDependenciesChange={onDependenciesChange}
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
  onDependenciesChange,
}: {
  task: ProjectTask;
  max: number;
  earlier: ProjectTask[];
  onDependenciesChange?: OnDependenciesChange;
}) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const dependsOn = taskDependencies(task);
  const titleOf = (step: number) => earlier.find((other) => other.step === step)?.title;

  function toggle(step: number) {
    const next = dependsOn.includes(step) ? dependsOn.filter((s) => s !== step) : [...dependsOn, step];
    onDependenciesChange?.(task.step, next.sort((a, b) => a - b));
  }

  return (
    <li>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-controls={detailsId}
        className="flex w-full items-center gap-3 py-2.5 pr-3 pl-5 text-left transition-colors hover:bg-violet-600/10"
      >
        <span className="grid size-6 shrink-0 place-items-center rounded-md bg-violet-600/20 text-xs font-semibold text-violet-200 tabular-nums">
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
        <span className="shrink-0 rounded-full bg-violet-500/10 px-2 py-0.5 text-[0.68rem] font-medium text-violet-200 tabular-nums">
          {task.storyPoints} SP
        </span>
        <ChevronDown
          className={`size-4 shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`}
          aria-hidden="true"
        />
      </button>

      {onDependenciesChange && (
        <div className="flex flex-wrap items-center gap-1.5 pr-4 pb-2.5 pl-14 text-xs">
          <span className="mr-0.5 text-slate-400">Depende de:</span>
          {earlier.length === 0 ? (
            <span className="text-slate-500">nenhuma etapa (é a primeira)</span>
          ) : (
            <div role="group" aria-label={`Etapas de que a etapa ${task.step} depende`} className="contents">
              {earlier.map((other) => {
                const selected = dependsOn.includes(other.step);
                return (
                  <button
                    key={other.step}
                    type="button"
                    aria-pressed={selected}
                    aria-label={`Etapa ${other.step}: ${other.title}`}
                    title={other.title}
                    onClick={() => toggle(other.step)}
                    className={`grid size-6 place-items-center rounded-md border text-[0.7rem] font-semibold tabular-nums transition ${
                      selected
                        ? "border-violet-400/70 bg-violet-600/40 text-white"
                        : "border-white/10 bg-white/5 text-slate-400 hover:border-violet-400/40 hover:text-slate-200"
                    }`}
                  >
                    {other.step}
                  </button>
                );
              })}
              {dependsOn.length === 0 && <span className="ml-1 text-emerald-300/80">pode ser feita em qualquer ordem</span>}
            </div>
          )}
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
            {!onDependenciesChange && (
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

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-[0.68rem] font-medium tracking-wide text-violet-300/80 uppercase">{label}</dt>
      <dd className="mt-0.5 text-slate-300">{value}</dd>
    </div>
  );
}
