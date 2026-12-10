"use client";

import { motion } from "framer-motion";
import { CalendarCheck2, CalendarOff, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { FixedBlock } from "@/lib/types";

const DAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"];

const inputClass =
  "w-full rounded-xl border border-purple-500/30 bg-ink-950 px-3 py-2 text-sm text-white [color-scheme:dark] placeholder:text-slate-500 focus:border-violet-400 focus:outline-none";

/** "Seg, Qua e Sex" / "Seg a Sex" / "Todos os dias". */
export function daysLabel(dias: number[]): string {
  const sorted = [...dias].sort((a, b) => a - b);
  if (sorted.length === 7) return "Todos os dias";
  const consecutive = sorted.length > 2 && sorted.every((d, i) => i === 0 || d === sorted[i - 1] + 1);
  if (consecutive) return `${DAYS[sorted[0]]} a ${DAYS[sorted.at(-1)!]}`;
  const names = sorted.map((d) => DAYS[d]);
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} e ${names.at(-1)}` : (names[0] ?? "");
}

const EMPTY = { nome: "", dias: [] as number[], inicio: "", fim: "" };

/** "19:00–22:30" or, crossing midnight, "22:00–06:00 (do dia seguinte)". */
export function rangeLabel(block: Pick<FixedBlock, "inicio" | "fim">): string {
  return `${block.inicio}–${block.fim}${block.fim <= block.inicio ? " (do dia seguinte)" : ""}`;
}

/**
 * Fixed busy times besides sleep (classes, work, gym), asked in the first-run setup and editable
 * later from the user menu ("Horários fixos"). They live only in Destrava, not on Google Calendar;
 * the Supervisor warns when an event overlaps one of them.
 */
export function FixedBlocksCard({
  initial = [],
  mode = "setup",
  active = true,
  answered,
  onSave,
  onSkip,
}: {
  initial?: FixedBlock[];
  /** setup: first-run ("Não tenho"); edit: from the menu ("Cancelar"). */
  mode?: "setup" | "edit";
  /** False when a reply streams or this is not the latest message. */
  active?: boolean;
  /** Once answered: the saved blocks, null for "Não tenho"/"Cancelar". */
  answered?: FixedBlock[] | null;
  onSave: (blocks: FixedBlock[]) => void;
  onSkip: () => void;
}) {
  const [blocks, setBlocks] = useState<FixedBlock[]>(initial);
  const [draft, setDraft] = useState(EMPTY);
  const [editing, setEditing] = useState<number | null>(null);

  if (answered !== undefined) {
    return (
      <p
        className={`mt-4 flex w-fit items-start gap-2 rounded-xl border px-3.5 py-2 text-sm ${
          answered?.length
            ? "border-emerald-400/25 bg-emerald-500/10 text-emerald-100"
            : "border-white/10 bg-white/5 text-slate-400"
        }`}
      >
        <CalendarCheck2 className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
        <span>
          {answered?.length
            ? answered.map((b, i) => (
                <span key={i} className="block">
                  {b.nome ? `${b.nome}: ` : ""}
                  {daysLabel(b.dias)}, {rangeLabel(b)}
                </span>
              ))
            : mode === "setup"
              ? "Sem horários fixos"
              : "Horários fixos mantidos"}
        </span>
      </p>
    );
  }

  if (!active) {
    return (
      <p className="mt-4 flex w-fit items-center gap-2 rounded-xl border border-white/10 bg-white/5 px-3.5 py-2 text-sm text-slate-400">
        <CalendarOff className="size-4 shrink-0" aria-hidden="true" />
        Horários fixos não salvos
      </p>
    );
  }

  const draftEmpty = !draft.dias.length && !draft.inicio && !draft.fim && !draft.nome;
  const error = draftEmpty
    ? null
    : !draft.dias.length
      ? "Escolha pelo menos um dia."
      : !draft.inicio || !draft.fim
        ? "Preencha o início e o fim."
        : draft.fim === draft.inicio
          ? "O início e o fim são iguais."
          : null;
  const draftValid = !draftEmpty && !error;

  function toggleDay(day: number) {
    setDraft((d) => ({ ...d, dias: d.dias.includes(day) ? d.dias.filter((x) => x !== day) : [...d.dias, day] }));
  }

  function addDraft() {
    if (!draftValid) return;
    const block: FixedBlock = { ...draft, nome: draft.nome.trim() || undefined };
    setBlocks((list) => (editing === null ? [...list, block] : list.map((b, i) => (i === editing ? block : b))));
    setDraft(EMPTY);
    setEditing(null);
  }

  function edit(index: number) {
    const b = blocks[index];
    setDraft({ nome: b.nome ?? "", dias: b.dias, inicio: b.inicio, fim: b.fim });
    setEditing(index);
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      className="mt-4 w-full max-w-md rounded-2xl border border-purple-500/25 bg-ink-900/80 p-4"
    >
      <p className="flex items-center gap-2 text-sm font-medium text-white">
        <CalendarOff className="size-4 text-violet-300" aria-hidden="true" />
        Horários fixos
      </p>
      <p className="mt-1 text-xs text-slate-400">
        Aulas, trabalho, academia… Ficam salvos só no Destrava,{" "}
        <strong className="text-slate-300">não no seu Google Agenda</strong>. Se um evento cair num deles, eu aviso
        antes de agendar.
      </p>

      {blocks.length > 0 && (
        <ul className="mt-3 space-y-1.5">
          {blocks.map((b, i) => (
            <li
              key={i}
              className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-sm ${
                editing === i ? "border-violet-400/60 bg-violet-500/10" : "border-white/10 bg-white/5"
              }`}
            >
              <span className="min-w-0 flex-1 text-slate-200">
                {b.nome && <span className="font-medium text-white">{b.nome} · </span>}
                {daysLabel(b.dias)} · {rangeLabel(b)}
              </span>
              <button type="button" onClick={() => edit(i)} aria-label="Editar" className="rounded-lg p-1 text-slate-400 hover:bg-white/10 hover:text-white">
                <Pencil className="size-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setBlocks((list) => list.filter((_, j) => j !== i))}
                aria-label="Remover"
                className="rounded-lg p-1 text-slate-400 hover:bg-white/10 hover:text-rose-300"
              >
                <Trash2 className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}

      {/* New (or edited) block */}
      <div className="mt-3 rounded-xl border border-dashed border-purple-500/25 p-3">
        <input
          value={draft.nome}
          onChange={(e) => setDraft((d) => ({ ...d, nome: e.target.value }))}
          placeholder="Nome (opcional), ex.: Aula"
          className={inputClass}
        />
        <div className="mt-2 grid grid-cols-7 gap-1" role="group" aria-label="Dias da semana">
          {DAYS.map((label, day) => {
            const on = draft.dias.includes(day);
            return (
              <button
                key={label}
                type="button"
                aria-pressed={on}
                onClick={() => toggleDay(day)}
                className={`rounded-lg border py-1.5 text-xs font-medium transition ${
                  on
                    ? "border-violet-400 bg-violet-500/25 text-white"
                    : "border-white/10 bg-white/5 text-slate-400 hover:text-white"
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
        <div className="mt-2 flex gap-2">
          <label className="flex flex-1 flex-col gap-1 text-xs text-slate-400">
            Das
            <input type="time" value={draft.inicio} onChange={(e) => setDraft((d) => ({ ...d, inicio: e.target.value }))} className={inputClass} />
          </label>
          <label className="flex flex-1 flex-col gap-1 text-xs text-slate-400">
            Até
            <input type="time" value={draft.fim} onChange={(e) => setDraft((d) => ({ ...d, fim: e.target.value }))} className={inputClass} />
          </label>
        </div>
        {error && <p className="mt-1.5 text-xs text-rose-300">{error}</p>}
        {!error && draft.inicio && draft.fim && draft.fim < draft.inicio && (
          <p className="mt-1.5 text-xs text-slate-400">Termina no dia seguinte.</p>
        )}
        <Button variant="secondary" onClick={addDraft} disabled={!draftValid} className="mt-2 w-full">
          <Plus className="size-4" />
          {editing === null ? "Adicionar bloqueio" : "Salvar alteração"}
        </Button>
      </div>

      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={onSkip} className="flex-1">
          {mode === "setup" ? "Não tenho" : "Cancelar"}
        </Button>
        <Button onClick={() => onSave(blocks)} disabled={mode === "setup" && blocks.length === 0} className="flex-1">
          Salvar horários
        </Button>
      </div>
    </motion.div>
  );
}
