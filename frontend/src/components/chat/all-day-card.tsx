"use client";

import { motion } from "framer-motion";
import { CalendarOff, Check, LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import type { AllDayRequest, DeadlineClass } from "@/lib/types";
import { busyDayLabel } from "@/services/project-planner";
import { scheduleService } from "@/services/project-service";

const CLASS_TEXT: Record<DeadlineClass, string> = {
  tranquilo: "🟢 Tranquilo",
  corrido: "🟡 Corrido",
  impossivel: "🔴 Impossível",
};

/** "seg 08/12" -> ["Seg", "08/12"] */
function splitLabel(date: string): [string, string] {
  const [weekday, day] = busyDayLabel(date).split(" ");
  return [weekday.charAt(0).toUpperCase() + weekday.slice(1), day];
}

/**
 * Days marked as busy all day (trip, holiday) before the deadline of a plan.
 * By default no step goes there; the user picks which days can be used.
 * With one day the card is a plain "use it or not"; with more, one toggle per day.
 */
export function AllDayCard({
  request,
  choice,
  disabled,
  onAnswer,
}: {
  request: AllDayRequest;
  /** Days released when the card was answered (undefined while it waits). */
  choice?: string[];
  disabled: boolean;
  onAnswer: (days: string[]) => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const answered = choice !== undefined;
  const chosen = answered ? choice : selected;
  const single = request.days.length === 1;
  const sameClass = request.respecting === request.releasingAll;

  const toggle = (date: string) =>
    setSelected((current) =>
      current.includes(date) ? current.filter((day) => day !== date) : [...current, date].sort(),
    );
  const allSelected = selected.length === request.days.length;
  const selection = useSelectionClass(request, selected, !answered && !single);

  return (
    <motion.article
      initial={{ opacity: 0, y: 12, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label="Dias ocupados o dia inteiro"
      className="relative w-full max-w-xl overflow-hidden rounded-2xl border border-amber-400/30 bg-ink-900/80 shadow-[0_10px_40px_-20px_rgb(251_191_36/0.45)] backdrop-blur"
    >
      <span aria-hidden="true" className="absolute inset-y-0 left-0 w-1 bg-gradient-to-b from-amber-300 to-amber-600" />
      <header className="flex items-center gap-3 border-b border-amber-400/15 py-3.5 pr-4 pl-5">
        <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-amber-400/15 text-amber-200">
          <CalendarOff className="size-4.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="font-display font-semibold">
            {single ? "Dia ocupado o dia inteiro" : `${request.days.length} dias ocupados o dia inteiro`}
          </p>
          <p className="text-xs text-muted">
            {single ? "Posso colocar etapas nesse dia?" : "Escolha quais dias posso usar para as etapas"}
          </p>
        </div>
      </header>

      <dl className="grid grid-cols-2 gap-2 border-b border-amber-400/10 py-3 pr-4 pl-5 text-xs">
        <div className="rounded-xl bg-white/5 px-3 py-2">
          <dt className="text-muted">{single ? "Sem usar o dia" : "Sem usar nenhum"}</dt>
          <dd className="mt-0.5 font-medium text-white">{CLASS_TEXT[request.respecting]}</dd>
        </div>
        <div className="rounded-xl bg-white/5 px-3 py-2">
          <dt className="text-muted">{single ? "Usando o dia" : "Usando todos"}</dt>
          <dd className="mt-0.5 font-medium text-white">{CLASS_TEXT[request.releasingAll]}</dd>
        </div>
        {sameClass && (
          <p className="col-span-2 text-muted">O prazo fica igual nos dois casos.</p>
        )}
      </dl>

      <div className="py-3.5 pr-4 pl-5">
        {single ? (
          <SingleDay date={request.days[0].date} events={request.days[0].events} released={answered && chosen.length > 0} />
        ) : (
          <>
            <ul role="group" aria-label="Dias que posso usar" className="grid grid-cols-[repeat(auto-fill,minmax(6.5rem,1fr))] gap-2">
              {request.days.map((day) => {
                const [weekday, date] = splitLabel(day.date);
                const on = chosen.includes(day.date);
                return (
                  <li key={day.date}>
                    <button
                      type="button"
                      aria-pressed={on}
                      disabled={answered || disabled}
                      onClick={() => toggle(day.date)}
                      title={day.events.join(", ")}
                      className={`relative flex w-full flex-col items-start rounded-xl border px-3 py-2 text-left transition disabled:cursor-default ${
                        on
                          ? "border-violet-400/70 bg-violet-600/25 text-white"
                          : "border-white/10 bg-white/5 text-slate-300 enabled:hover:border-violet-400/50 enabled:hover:bg-white/10"
                      } ${answered && !on ? "opacity-50" : ""}`}
                    >
                      {on && (
                        <Check className="absolute top-2 right-2 size-3.5 text-violet-200" aria-hidden="true" />
                      )}
                      <span className="font-display text-sm font-semibold">{weekday}</span>
                      <span className="text-xs tabular-nums text-muted">{date}</span>
                      <span className="mt-1 w-full truncate text-[0.7rem] text-amber-200/90">{day.events.join(", ")}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {!answered && <SelectionClass state={selection} respecting={request.respecting} />}
            {!answered && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => setSelected(allSelected ? [] : request.days.map((day) => day.date))}
                className="mt-2 text-xs text-violet-300 underline-offset-2 hover:text-violet-200 hover:underline disabled:opacity-50"
              >
                {allSelected ? "Limpar seleção" : "Selecionar todos"}
              </button>
            )}
          </>
        )}
      </div>

      <footer className="flex flex-wrap items-center gap-3 border-t border-amber-400/10 py-3 pr-4 pl-5">
        {answered ? (
          <p role="status" className="text-xs text-muted">
            {chosen.length === 0
              ? "Nenhum dia liberado: as etapas ficam fora desses dias."
              : `Liberado: ${chosen.map(busyDayLabel).join(", ")}.`}
          </p>
        ) : single ? (
          <>
            <Button disabled={disabled} onClick={() => onAnswer([request.days[0].date])}>
              Usar este dia
            </Button>
            <Button variant="secondary" disabled={disabled} onClick={() => onAnswer([])}>
              Não usar
            </Button>
          </>
        ) : (
          <>
            <Button disabled={disabled || selected.length === 0} onClick={() => onAnswer(selected)}>
              {selected.length === 0
                ? "Liberar dias"
                : `Liberar ${selected.length} ${selected.length === 1 ? "dia" : "dias"}`}
            </Button>
            <Button variant="secondary" disabled={disabled} onClick={() => onAnswer([])}>
              Não liberar nenhum
            </Button>
          </>
        )}
      </footer>
    </motion.article>
  );
}

function SingleDay({ date, events, released }: { date: string; events: string[]; released: boolean }) {
  const [weekday, day] = splitLabel(date);
  return (
    <p className="flex items-center gap-3 rounded-xl border border-white/10 bg-white/5 px-3 py-2.5">
      <span className="font-display text-sm font-semibold text-white">
        {weekday} <span className="font-normal tabular-nums text-muted">{day}</span>
      </span>
      <span className="truncate text-xs text-amber-200/90">{events.join(", ")}</span>
      {released && <Check className="ml-auto size-4 text-violet-200" aria-label="Liberado" />}
    </p>
  );
}

type SelectionState = { kind: "ready"; value: DeadlineClass } | { kind: "loading" } | { kind: "error" };

/**
 * Deadline class for the days ticked right now. No day and every day are already
 * known; any other mix asks the backend (the question stays open meanwhile).
 */
function useSelectionClass(request: AllDayRequest, selected: string[], active: boolean): SelectionState {
  const key = selected.join(",");
  const known: DeadlineClass | null =
    selected.length === 0
      ? request.respecting
      : selected.length === request.days.length
        ? request.releasingAll
        : null;
  const [fetched, setFetched] = useState<{ key: string; state: SelectionState } | null>(null);

  useEffect(() => {
    if (!active || known) return;
    const controller = new AbortController();
    // Short pause: quick clicks on several days make a single request.
    const timer = setTimeout(() => {
      scheduleService
        .simulateAllDay(key.split(","), controller.signal)
        .then((dto) =>
          setFetched({
            key,
            state: dto.classificacao ? { kind: "ready", value: dto.classificacao } : { kind: "error" },
          }),
        )
        .catch((error: unknown) => {
          if (!controller.signal.aborted) setFetched({ key, state: { kind: "error" } });
          return error;
        });
    }, 200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [active, known, key]);

  if (known) return { kind: "ready", value: known };
  return fetched?.key === key ? fetched.state : { kind: "loading" };
}

function SelectionClass({ state, respecting }: { state: SelectionState; respecting: DeadlineClass }) {
  const changed = state.kind === "ready" && state.value !== respecting;
  return (
    <p
      role="status"
      aria-live="polite"
      className={`mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border px-3 py-2 text-xs ${
        changed ? "border-violet-400/50 bg-violet-600/15" : "border-white/10 bg-white/5"
      }`}
    >
      <span className="text-muted">Com os dias marcados:</span>
      {state.kind === "ready" && <span className="font-medium text-white">{CLASS_TEXT[state.value]}</span>}
      {state.kind === "loading" && (
        <span className="inline-flex items-center gap-1.5 text-slate-300">
          <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
          Calculando…
        </span>
      )}
      {state.kind === "error" && <span className="text-red-300">não consegui calcular agora</span>}
      {changed && <span className="text-violet-200">· o prazo muda</span>}
    </p>
  );
}
