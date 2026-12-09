"use client";

import { motion, useReducedMotion } from "framer-motion";
import { Check, Clock, Sparkles, Trophy } from "lucide-react";
import type { ReactNode } from "react";
import { formatMinutes } from "@/lib/format";
import type { TaskAchievement } from "@/lib/types";

interface TaskCelebrationProps {
  achievement: TaskAchievement;
  /** Minutes the student said they spent. */
  spentMinutes: number;
  /** Minutes the slot took on the calendar (pauses included). */
  scheduledMinutes: number;
  /** Picks the encouragement line, so it stays the same while the screen is open. */
  seed: string;
}

const MESSAGES = [
  "Mais um passo dado. É assim que o projeto sai do papel.",
  "Você destravou mais uma etapa. Bom trabalho!",
  "Feito é melhor que perfeito, e esta etapa está feita.",
  "Constância vence motivação. Continue nesse ritmo!",
  "Uma etapa a menos entre você e a entrega.",
];

/** Dracula palette, the same as the rest of the app. */
const CONFETTI_COLORS = ["#bd93f9", "#ff79c6", "#50fa7b", "#f1fa8c", "#8be9fd", "#ffb86c"];
const CONFETTI_COUNT = 26;

function hash(text: string): number {
  let value = 0;
  for (const char of text) value = (value * 31 + char.charCodeAt(0)) >>> 0;
  return value;
}

/** Headline of the screen: finishing the project or crossing half of it is worth more. */
export function celebrationTitle(achievement: TaskAchievement): string {
  const progress = achievement.progress;
  if (progress && progress.done >= progress.total) return "Projeto concluído!";
  if (progress && progress.done * 2 >= progress.total && (progress.done - 1) * 2 < progress.total) {
    return "Metade do projeto!";
  }
  return "Etapa concluída!";
}

export function celebrationMessage(achievement: TaskAchievement, seed: string): string {
  const progress = achievement.progress;
  if (progress && progress.done >= progress.total) {
    return "Todas as sessões do plano estão feitas. Hora de comemorar a entrega!";
  }
  return MESSAGES[hash(seed) % MESSAGES.length];
}

/** Compares the time spent with the slot that was scheduled for it. */
function paceLabel(spent: number, scheduled: number): string | null {
  if (scheduled <= 0) return null;
  const diff = scheduled - spent;
  if (Math.abs(diff) <= 5) return "No tempo agendado";
  if (diff > 0) return `${formatMinutes(diff)} antes do agendado`;
  return `${formatMinutes(-diff)} além do agendado`;
}

/** The congratulations screen shown in the modal after a plan step is marked as done. */
export function TaskCelebration({ achievement, spentMinutes, scheduledMinutes, seed }: TaskCelebrationProps) {
  const reduceMotion = useReducedMotion();
  const progress = achievement.progress;
  const projectDone = Boolean(progress && progress.done >= progress.total);
  const pace = paceLabel(spentMinutes, scheduledMinutes);
  const percent = progress ? Math.round((progress.done / progress.total) * 100) : 0;
  const previousPercent = progress ? Math.round(((progress.done - 1) / progress.total) * 100) : 0;

  return (
    <div className="relative flex flex-col items-center text-center">
      <div className="relative grid size-28 place-items-center">
        {!reduceMotion && <Confetti seed={seed} />}
        {!reduceMotion && (
          <motion.span
            aria-hidden="true"
            className="absolute inset-0 rounded-full border-2 border-emerald-400/60"
            initial={{ scale: 0.6, opacity: 0.9 }}
            animate={{ scale: 1.6, opacity: 0 }}
            transition={{ duration: 0.9, ease: "easeOut", delay: 0.15 }}
          />
        )}
        <motion.div
          className={`grid size-20 place-items-center rounded-full shadow-[0_0_40px_-6px_rgb(80_250_123/0.7)] ${
            projectDone
              ? "bg-gradient-to-b from-amber-300 to-amber-500"
              : "bg-gradient-to-b from-emerald-300 to-emerald-500"
          }`}
          initial={reduceMotion ? { opacity: 0 } : { scale: 0, rotate: -30 }}
          animate={reduceMotion ? { opacity: 1 } : { scale: 1, rotate: 0 }}
          transition={reduceMotion ? { duration: 0.2 } : { type: "spring", stiffness: 420, damping: 16 }}
        >
          {projectDone ? (
            <Trophy className="size-10 text-ink-950" strokeWidth={2.4} aria-hidden="true" />
          ) : (
            <Check className="size-11 text-ink-950" strokeWidth={3} aria-hidden="true" />
          )}
        </motion.div>
      </div>

      <motion.p
        role="status"
        className="mt-4 max-w-xs text-sm text-slate-300"
        initial={{ opacity: 0, y: reduceMotion ? 0 : 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: reduceMotion ? 0 : 0.25 }}
      >
        {celebrationMessage(achievement, seed)}
      </motion.p>

      <motion.ul
        aria-label="Resumo da etapa"
        className="mt-5 flex flex-wrap justify-center gap-2"
        initial="hidden"
        animate="visible"
        variants={{ visible: { transition: { staggerChildren: reduceMotion ? 0 : 0.08, delayChildren: 0.35 } } }}
      >
        {achievement.storyPoints !== null && (
          <Chip reduceMotion={reduceMotion} tone="violet">
            <Sparkles className="size-3.5" aria-hidden="true" />+{achievement.storyPoints} story points
          </Chip>
        )}
        <Chip reduceMotion={reduceMotion} tone="slate">
          <Clock className="size-3.5" aria-hidden="true" />
          {formatMinutes(spentMinutes)}
          {pace && <span className="text-muted">· {pace}</span>}
        </Chip>
      </motion.ul>

      {progress && (
        <motion.div
          className="mt-6 w-full rounded-2xl border border-purple-500/20 bg-white/[0.03] p-4 text-left"
          initial={{ opacity: 0, y: reduceMotion ? 0 : 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: reduceMotion ? 0 : 0.5 }}
        >
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span className="font-medium">Progresso do projeto</span>
            <span className="tabular-nums text-muted">
              {progress.done} de {progress.total} sessões
            </span>
          </div>
          <div
            role="progressbar"
            aria-label="Sessões do projeto concluídas"
            aria-valuemin={0}
            aria-valuemax={progress.total}
            aria-valuenow={progress.done}
            className="mt-2.5 h-2.5 overflow-hidden rounded-full bg-ink-800"
          >
            <motion.div
              className={`h-full rounded-full ${
                projectDone
                  ? "bg-gradient-to-r from-amber-300 to-amber-500"
                  : "bg-gradient-to-r from-violet-400 to-emerald-400"
              }`}
              initial={{ width: `${reduceMotion ? percent : Math.max(previousPercent, 0)}%` }}
              animate={{ width: `${percent}%` }}
              transition={{ duration: reduceMotion ? 0 : 0.9, delay: reduceMotion ? 0 : 0.65, ease: "easeOut" }}
            />
          </div>
        </motion.div>
      )}
    </div>
  );
}

function Chip({
  children,
  tone,
  reduceMotion,
}: {
  children: ReactNode;
  tone: "violet" | "slate";
  reduceMotion: boolean | null;
}) {
  const colors =
    tone === "violet"
      ? "border-violet-400/40 bg-violet-500/15 text-violet-100"
      : "border-purple-500/20 bg-white/5 text-slate-200";
  return (
    <motion.li
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${colors}`}
      variants={{
        hidden: { opacity: 0, scale: reduceMotion ? 1 : 0.8 },
        visible: { opacity: 1, scale: 1 },
      }}
    >
      {children}
    </motion.li>
  );
}

/** A short burst of paper pieces around the badge; decorative only. */
function Confetti({ seed }: { seed: string }) {
  const base = hash(seed);
  const pieces = Array.from({ length: CONFETTI_COUNT }, (_, index) => {
    const random = (salt: number) => (((base + index * 7919 + salt * 104729) % 1000) / 1000);
    const angle = (index / CONFETTI_COUNT) * Math.PI * 2 + random(1) * 0.4;
    const distance = 70 + random(2) * 70;
    return {
      x: Math.cos(angle) * distance,
      y: Math.sin(angle) * distance - 20,
      rotate: (random(3) - 0.5) * 540,
      color: CONFETTI_COLORS[index % CONFETTI_COLORS.length],
      round: index % 3 === 0,
      delay: random(4) * 0.12,
    };
  });
  return (
    <div aria-hidden="true" className="pointer-events-none absolute inset-0">
      {pieces.map((piece, index) => (
        <motion.span
          key={index}
          className={`absolute top-1/2 left-1/2 -mt-1 -ml-1 ${piece.round ? "size-2 rounded-full" : "h-2.5 w-1.5 rounded-[2px]"}`}
          style={{ backgroundColor: piece.color }}
          initial={{ x: 0, y: 0, opacity: 1, rotate: 0, scale: 0.4 }}
          animate={{
            x: piece.x,
            y: [0, piece.y, piece.y + 40],
            opacity: [1, 1, 0],
            rotate: piece.rotate,
            scale: 1,
          }}
          transition={{ duration: 1.3, delay: 0.1 + piece.delay, ease: "easeOut", times: [0, 0.55, 1] }}
        />
      ))}
    </div>
  );
}
