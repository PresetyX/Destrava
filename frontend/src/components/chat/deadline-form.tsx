"use client";

import { motion } from "framer-motion";
import { CalendarCheck2, CalendarDays, CalendarX2, Info } from "lucide-react";
import { type FormEvent, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { formatLongDate } from "@/lib/format";
import type { ChatMessage } from "@/lib/types";
import { todayIso } from "@/services/project-planner";

type Form = NonNullable<ChatMessage["deadlineRequest"]>;

/** "2026-12-23" -> "23/12/2026" */
const brDate = (iso: string) => iso.split("-").reverse().join("/");
const longDate = (iso: string) => formatLongDate(`${iso}T12:00:00`);

/**
 * Deadline of a project, confirmed before the Planejador runs.
 *
 * The date field (native calendar) comes pre-filled with the deadline read from the
 * description, with "Detectamos ..., confira", or empty when there is none. Past dates
 * cannot be picked and the project is not sent without a date. While it waits, the chat is
 * blocked: the user sends a date or clicks "Cancelar" to drop the project.
 */
export function DeadlineForm({
  form,
  active,
  onConfirm,
  onCancel,
}: {
  form: Form;
  /** False when the user already moved on (this is not the latest message) or a reply streams. */
  active: boolean;
  onConfirm: (deadline: string) => void;
  onCancel: () => void;
}) {
  const today = todayIso();
  const [value, setValue] = useState(form.detected && form.detected >= today ? form.detected : "");
  const inputId = useId();
  const hintId = useId();
  const isPast = value !== "" && value < today;
  const valid = value !== "" && !isPast;

  if (form.status === "confirmed" && form.confirmed) {
    return (
      <p className="mt-4 flex w-fit items-center gap-2 rounded-xl border border-emerald-400/25 bg-emerald-500/10 px-3.5 py-2 text-sm text-emerald-100">
        <CalendarCheck2 className="size-4 shrink-0" aria-hidden="true" />
        Prazo confirmado: {longDate(form.confirmed)}
      </p>
    );
  }

  if (form.status === "cancelled") {
    return (
      <p className="mt-4 flex w-fit items-center gap-2 rounded-xl border border-white/10 bg-white/5 px-3.5 py-2 text-sm text-slate-400">
        <CalendarX2 className="size-4 shrink-0" aria-hidden="true" />
        Planejamento cancelado
      </p>
    );
  }

  if (!active) {
    return (
      <p className="mt-4 flex w-fit items-center gap-2 rounded-xl border border-white/10 bg-white/5 px-3.5 py-2 text-sm text-slate-400">
        <CalendarDays className="size-4 shrink-0" aria-hidden="true" />
        Prazo não confirmado
      </p>
    );
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid) onConfirm(value);
  }

  const hint = form.detected
    ? { tone: "detected", text: <>Detectamos <strong className="text-white">{brDate(form.detected)}</strong>, confira.</> }
    : form.notice
      ? { tone: "warning", text: <>{form.notice}</> }
      : { tone: "empty", text: <>Não encontrei um prazo na sua mensagem. Escolha a data de entrega.</> };

  return (
    <motion.form
      onSubmit={submit}
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label="Prazo de entrega do projeto"
      className="mt-4 w-full max-w-sm rounded-2xl border border-purple-500/25 bg-ink-900/80 p-4"
    >
      <label htmlFor={inputId} className="flex items-center gap-2 text-sm font-medium text-white">
        <CalendarDays className="size-4 text-violet-300" aria-hidden="true" />
        Prazo de entrega
      </label>
      <p
        id={hintId}
        className={`mt-2 flex items-start gap-1.5 text-xs ${
          hint.tone === "detected" ? "text-violet-200" : hint.tone === "warning" ? "text-amber-200" : "text-slate-400"
        }`}
      >
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <span>{hint.text}</span>
      </p>
      <input
        id={inputId}
        type="date"
        required
        min={today}
        value={value}
        onChange={(event) => setValue(event.target.value)}
        aria-describedby={hintId}
        aria-invalid={isPast || undefined}
        className="mt-3 w-full rounded-xl border border-purple-500/30 bg-ink-950 px-3 py-2 text-sm text-white [color-scheme:dark] focus:border-violet-400 focus:outline-none"
      />
      {isPast && <p className="mt-1.5 text-xs text-rose-300">Escolha uma data a partir de hoje.</p>}
      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={onCancel} className="flex-1">
          Cancelar
        </Button>
        <Button type="submit" disabled={!valid} className="flex-[2]">
          Planejar projeto
        </Button>
      </div>
    </motion.form>
  );
}
