"use client";

import { motion } from "framer-motion";
import { CalendarPlus, Eye, type LucideIcon, Target } from "lucide-react";
import { LogoMark } from "@/components/ui/logo";
import { useChatStore } from "@/store/chat-store";

interface Suggestion {
  icon: LucideIcon;
  title: string;
  /** Sent as a chat message when the card is clicked. Complete on purpose: no follow-up question. */
  prompt: string;
  /** Takes the whole row (long examples). */
  wide?: boolean;
}

/**
 * One example per thing the chat does. Each one is complete, so it runs without a follow-up:
 * the project says where it runs, its features and technologies, and a relative deadline (never
 * outdated); the event has a day plus start and end time (the Supervisor never guesses them).
 */
const SUGGESTIONS: Suggestion[] = [
  {
    icon: Target,
    title: "Planejar um projeto",
    prompt:
      "Quero criar um app de receitas para celular em React Native, com backend em Node.js e banco PostgreSQL: cadastro e login, busca de receitas por ingrediente, favoritos e lista de compras. Prazo de 3 semanas.",
    wide: true,
  },
  {
    icon: Eye,
    title: "Ver a agenda",
    prompt: "Quais horários livres eu tenho amanhã?",
  },
  {
    icon: CalendarPlus,
    title: "Marcar um compromisso",
    prompt: "Marque estudar cálculo amanhã das 14h às 16h",
  },
];

export function EmptyState({ userFirstName }: { userFirstName: string }) {
  const sendMessage = useChatStore((state) => state.sendMessage);

  return (
    <div className="mx-auto flex min-h-full max-w-2xl flex-col items-center justify-center py-10 text-center">
      <motion.div
        initial={{ opacity: 0, scale: 0.9 }}
        animate={{ opacity: 1, scale: 1 }}
        transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
        className="relative"
      >
        <span
          aria-hidden="true"
          className="animate-pulse-glow absolute -inset-10 rounded-full bg-violet-600/40 blur-3xl"
        />
        <LogoMark className="relative h-20" />
      </motion.div>

      <motion.h1
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: 0.1, duration: 0.5 }}
        className="mt-7 font-display text-2xl font-semibold tracking-tight text-balance sm:text-3xl"
      >
        Olá, {userFirstName}. O que vamos <span className="text-gradient">destravar</span> hoje?
      </motion.h1>
      <motion.p
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: 0.18, duration: 0.5 }}
        className="mt-3 text-muted"
      >
        Descreva um projeto e o prazo que eu divido em etapas e encaixo na sua agenda. Também posso mostrar seus
        horários livres e agendar, editar ou excluir compromissos, tudo pelo chat.
      </motion.p>

      <ul className="mt-9 grid w-full gap-3 text-left sm:grid-cols-2">
        {SUGGESTIONS.map(({ icon: Icon, title, prompt, wide }, index) => (
          <motion.li
            key={title}
            className={wide ? "sm:col-span-2" : undefined}
            initial={{ opacity: 0, y: 14 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.25 + index * 0.07, duration: 0.45 }}
          >
            <button
              type="button"
              onClick={() => void sendMessage(prompt)}
              className="group flex h-full w-full items-start gap-3 rounded-2xl border border-purple-500/20 bg-ink-900/70 p-4 text-left transition hover:-translate-y-0.5 hover:border-violet-400/60 hover:bg-violet-600/10 hover:shadow-[0_10px_40px_-16px_rgb(189_147_249/0.9)]"
            >
              <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-violet-600/20 text-violet-300 transition group-hover:bg-violet-500 group-hover:text-ink-950">
                <Icon className="size-4" aria-hidden="true" />
              </span>
              <span>
                <span className="block text-sm font-medium text-white">{title}</span>
                <span className="mt-0.5 block text-sm text-muted">“{prompt}”</span>
              </span>
            </button>
          </motion.li>
        ))}
      </ul>
    </div>
  );
}
