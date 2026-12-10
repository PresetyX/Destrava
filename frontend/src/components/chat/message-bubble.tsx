"use client";

import { motion } from "framer-motion";
import { CalendarPlus, Check, CircleAlert, Copy, Square, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { LogoMark } from "@/components/ui/logo";
import { memo, useState } from "react";
import { formatTime } from "@/lib/format";
import { getModel } from "@/lib/models";
import type { ChatMessage, ConfirmationLabels } from "@/lib/types";
import { useChatStore } from "@/store/chat-store";
import { toast } from "@/store/toast-store";
import { useUiStore } from "@/store/ui-store";
import { AllDayCard } from "./all-day-card";
import { CalendarEventCard } from "./calendar-event-card";
import { CalendarPlanCard } from "./calendar-plan-card";
import { Markdown } from "./markdown";
import { ConfirmationCard } from "./confirmation-card";
import { DeadlineForm } from "./deadline-form";
import { FixedBlocksCard } from "./fixed-blocks-card";
import { ProjectPlanCard } from "./project-plan-card";

export const MessageBubble = memo(function MessageBubble({ message }: { message: ChatMessage }) {
  return message.role === "user" ? (
    <UserMessage message={message} />
  ) : (
    <AssistantMessage message={message} />
  );
});

function UserMessage({ message }: { message: ChatMessage }) {
  const [copied, setCopied] = useState(false);

  async function copyMessage() {
    try {
      await navigator.clipboard.writeText(message.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      toast.error("Não foi possível copiar a mensagem.");
    }
  }

  return (
    <motion.li
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.25 }}
      className="flex flex-col items-end"
    >
      <span className="sr-only">Você disse:</span>
      <div className="max-w-[85%] rounded-2xl rounded-br-md bg-gradient-to-br from-violet-700 to-violet-800 px-4 py-2.5 text-[0.9375rem] leading-relaxed break-words whitespace-pre-wrap shadow-[0_8px_30px_-12px_rgb(189_147_249/0.9)] sm:max-w-[75%]">
        {message.content}
      </div>
      <div className="mt-1 mr-1 flex items-center gap-2">
        <time dateTime={message.createdAt} className="text-[0.68rem] text-slate-500">
          {formatTime(message.createdAt)}
        </time>
        <button
          type="button"
          onClick={copyMessage}
          aria-label={copied ? "Mensagem copiada" : "Copiar mensagem"}
          className="inline-flex items-center gap-1 rounded px-1.5 py-1 text-[0.68rem] text-slate-500 transition hover:bg-white/5 hover:text-slate-200 focus-visible:outline-2 focus-visible:outline-violet-400"
        >
          {copied ? (
            <Check className="size-3.5 text-emerald-300" aria-hidden="true" />
          ) : (
            <Copy className="size-3.5" aria-hidden="true" />
          )}
          <span aria-live="polite">{copied ? "Copiado" : "Copiar"}</span>
        </button>
      </div>
    </motion.li>
  );
}

function AssistantMessage({ message }: { message: ChatMessage }) {
  const isStreaming = message.status === "streaming";
  const isThinking = isStreaming && message.content === "";
  const isError = message.status === "error";
  const actions = message.calendarActions ?? [];
  const openAgenda = useUiStore((state) => state.openAgenda);
  const isGenerating = useChatStore((state) => state.isGenerating);
  const setTaskDependencies = useChatStore((state) => state.setTaskDependencies);
  const replanTask = useChatStore((state) => state.replanTask);
  const restoreTask = useChatStore((state) => state.restoreTask);
  const confirmDeadline = useChatStore((state) => state.confirmDeadline);
  const cancelDeadline = useChatStore((state) => state.cancelDeadline);
  const answerFixedBlocks = useChatStore((state) => state.answerFixedBlocks);
  const answerConfirmation = useChatStore((state) => state.answerConfirmation);
  // Only the latest message's form can be sent: once the user moves on, it is a record.
  const isLatest = useChatStore((state) => state.messages.at(-1)?.id === message.id);
  const planEditable = message.confirmation === "pending" && message.status === "done" && !isGenerating;
  const answerAllDay = useChatStore((state) => state.answerAllDay);

  return (
    <motion.li
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.25 }}
      className="flex gap-3"
    >
      <span
        aria-hidden="true"
        className={`mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg bg-ink-950 ring-1 ring-violet-500/60 ${
          isStreaming ? "animate-pulse shadow-[0_0_22px_rgb(189_147_249/0.9)]" : ""
        }`}
      >
        <LogoMark className="h-5" />
      </span>

      <div className="min-w-0 flex-1">
        <p className="mb-1.5 flex flex-wrap items-baseline gap-x-2 text-xs text-muted">
          <span className="font-medium text-violet-200">Destrava</span>
          {message.modelId && <span>{getModel(message.modelId).shortName}</span>}
          <time dateTime={message.createdAt} className="text-slate-500">
            {formatTime(message.createdAt)}
          </time>
        </p>

        {isThinking ? (
          <ThinkingDots label={message.statusText} />
        ) : isError ? (
          <p
            role="alert"
            className="flex items-start gap-2 rounded-xl border border-red-500/30 bg-red-500/10 px-3.5 py-3 text-sm text-red-200"
          >
            <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            {message.content}
          </p>
        ) : (
          <div className="text-slate-200">
            <Markdown content={message.content} />
            {isStreaming && (
              <span
                aria-hidden="true"
                className="animate-blink mt-1 inline-block h-4 w-2 rounded-sm bg-violet-400"
              />
            )}
          </div>
        )}

        {actions.length === 1 && (
          <div className="mt-4">
            <CalendarEventCard action={actions[0]} />
          </div>
        )}
        {actions.length > 1 && (
          <div className="mt-4">
            <CalendarPlanCard actions={actions} />
          </div>
        )}

        {message.fixedBlocks && message.status === "done" && (
          <FixedBlocksCard
            initial={message.fixedBlocks.blocks}
            mode={message.fixedBlocks.mode}
            active={isLatest && !isGenerating}
            answered={message.fixedBlocks.status === "pending" ? undefined : (message.fixedBlocks.saved ?? null)}
            onSave={(blocks) => void answerFixedBlocks(message.id, blocks)}
            onSkip={() => void answerFixedBlocks(message.id, null)}
          />
        )}

        {message.deadlineRequest && message.status === "done" && (
          <DeadlineForm
            form={message.deadlineRequest}
            active={isLatest && !isGenerating}
            onConfirm={(deadline) => void confirmDeadline(message.id, deadline)}
            onCancel={() => void cancelDeadline(message.id)}
          />
        )}

        {message.projectPlan && (
          <div className="mt-4">
            <ProjectPlanCard
              plan={message.projectPlan}
              // Editable only while the plan waits for Sim or Não (afterwards it is a record).
              onDependenciesChange={
                planEditable ? (step, dependsOn) => setTaskDependencies(message.id, step, dependsOn) : undefined
              }
              onReplan={planEditable ? (step, feedback, signal) => replanTask(message.id, step, feedback, signal) : undefined}
              onRestore={planEditable ? (task) => restoreTask(message.id, task) : undefined}
            />
          </div>
        )}

        {message.confirmationForm && message.status === "done" && (
          <ConfirmationCard
            card={message.confirmationForm}
            active={isLatest && !isGenerating && message.confirmation === "pending"}
            onAnswer={(confirmed, values) => void answerConfirmation(message.id, confirmed, values)}
          />
        )}

        {message.allDayRequest && message.status === "done" && (
          <div className="mt-4">
            <AllDayCard
              request={message.allDayRequest}
              choice={message.confirmation === "pending" ? undefined : (message.allDayChoice ?? [])}
              disabled={isGenerating}
              onAnswer={(days) => void answerAllDay(message.id, days)}
            />
          </div>
        )}

        {message.confirmation === "pending" && !message.confirmationForm && message.status === "done" && !message.allDayRequest && (
          <ConfirmationButtons messageId={message.id} labels={message.confirmationLabels} />
        )}

        {(Boolean(message.quickReplies?.length) || message.canStop === true) && message.status === "done" && (
          <QuickReplies
            messageId={message.id}
            options={message.quickReplies ?? []}
            canStop={message.canStop ?? false}
          />
        )}

        {message.endsConversation && message.status === "done" && (
          <p
            role="status"
            className="mt-4 flex items-center gap-3 text-xs text-muted before:h-px before:flex-1 before:bg-purple-500/25 after:h-px after:flex-1 after:bg-purple-500/25"
          >
            Conversa encerrada · sua próxima mensagem começa uma conversa nova
          </p>
        )}

        {message.suggestsManualPanel && message.status === "done" && (
          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={openAgenda}
              aria-haspopup="dialog"
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-purple-500/30 bg-violet-600/10 px-3.5 text-sm font-medium text-violet-100 transition hover:border-violet-400/70 hover:bg-violet-600/25 hover:text-white"
            >
              <CalendarPlus className="size-4" aria-hidden="true" />
              Abrir painel manual
            </button>
          </div>
        )}
      </div>
    </motion.li>
  );
}

/** The only way to answer a yes/no question: nothing typed is interpreted. */
function ConfirmationButtons({
  messageId,
  labels = { yes: "Sim", no: "Não" },
}: {
  messageId: string;
  labels?: ConfirmationLabels;
}) {
  const answer = useChatStore((state) => state.answerConfirmation);
  const isGenerating = useChatStore((state) => state.isGenerating);
  // A step being replanned: "Confirmar plano" would send the old version.
  const isReplanning = useChatStore((state) => state.isReplanning);
  const busy = isGenerating || isReplanning;

  return (
    <div role="group" aria-label="Responder à pergunta" className="mt-4 flex flex-wrap gap-3">
      <Button
        className="min-w-28"
        disabled={busy}
        icon={<Check className="size-4" aria-hidden="true" />}
        onClick={() => void answer(messageId, true)}
      >
        {labels.yes}
      </Button>
      <Button
        variant="secondary"
        className="min-w-28"
        disabled={busy}
        icon={<X className="size-4" aria-hidden="true" />}
        onClick={() => void answer(messageId, false)}
      >
        {labels.no}
      </Button>
    </div>
  );
}

/** Suggested answers for the latest question, plus "Parar" when it can be left; typing still works. */
function QuickReplies({
  messageId,
  options,
  canStop,
}: {
  messageId: string;
  options: string[];
  canStop: boolean;
}) {
  const send = useChatStore((state) => state.sendMessage);
  const isGenerating = useChatStore((state) => state.isGenerating);
  // Only the latest message offers them: once answered, the buttons go away.
  const isLatest = useChatStore((state) => state.messages.at(-1)?.id === messageId);
  if (!isLatest) return null;

  return (
    <div role="group" aria-label="Respostas rápidas" className="mt-4 flex flex-wrap gap-2">
      {options.map((option) => (
        <button
          key={option}
          type="button"
          disabled={isGenerating}
          onClick={() => void send(option)}
          className="inline-flex h-9 items-center rounded-lg border border-purple-500/30 bg-violet-600/10 px-3.5 text-sm font-medium text-violet-100 transition hover:border-violet-400/70 hover:bg-violet-600/25 hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {option}
        </button>
      ))}
      {canStop && (
        <button
          type="button"
          disabled={isGenerating}
          onClick={() => void send("Parar")}
          className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/10 bg-white/5 px-3.5 text-sm font-medium text-slate-300 transition hover:border-white/25 hover:bg-white/10 hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Square className="size-3.5" aria-hidden="true" />
          Parar
        </button>
      )}
    </div>
  );
}

function ThinkingDots({ label }: { label?: string }) {
  return (
    <p className="flex min-h-7 items-center gap-1.5" role="status">
      <span className="sr-only">{label ?? "O assistente está pensando…"}</span>
      {[0, 1, 2].map((index) => (
        <motion.span
          key={index}
          aria-hidden="true"
          className="size-2 rounded-full bg-violet-400"
          animate={{ opacity: [0.3, 1, 0.3], y: [0, -3, 0] }}
          transition={{ duration: 1.1, repeat: Infinity, delay: index * 0.16 }}
        />
      ))}
      {label && (
        <span aria-hidden="true" className="ml-2 text-sm text-muted">
          {label}
        </span>
      )}
    </p>
  );
}
