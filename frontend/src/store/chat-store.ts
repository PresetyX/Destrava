import { create } from "zustand";
import { persist } from "zustand/middleware";
import { SYSTEM_PROMPT } from "@/lib/assistant-rules";
import { createId, formatLongDate } from "@/lib/format";
import { DEFAULT_MODEL_ID } from "@/lib/models";
import type { ChatMessage, ConfirmationValues, ModelId, ProjectTask } from "@/lib/types";
import { ApiError, isAbortError, request } from "@/services/http";
import {
  cancelDeadlineRequest,
  pendingPlan,
  planWithDeadline,
  replacePendingTask,
  resetProjectPlanner,
  updatePendingDependencies,
} from "@/services/project-planner";
import { projectService } from "@/services/project-service";
import {
  type InferenceChunk,
  type InferenceMessage,
  inferenceService,
} from "@/services/inference-service";
import {
  onboardingCanStop,
  onboardingQuickReplies,
  pendingOnboarding,
  startOnboarding,
} from "@/services/onboarding";
import { useCalendarStore } from "./calendar-store";

interface ChatState {
  messages: ChatMessage[];
  selectedModelId: ModelId;
  isGenerating: boolean;
  /** A step of the pending plan is being replanned: the plan buttons wait for it. */
  isReplanning: boolean;
  /** The last reply settled the request: the next message starts a fresh conversation. */
  conversationEnded: boolean;
  selectModel: (modelId: ModelId) => void;
  sendMessage: (text: string) => Promise<void>;
  /**
   * A click on Sim or Não (or Confirmar or Cancelar on a confirmation card) below the assistant
   * message that asked. `values`: date and time corrected on the card.
   */
  answerConfirmation: (messageId: string, confirmed: boolean, values?: ConfirmationValues) => Promise<void>;
  /** The deadline form was sent (YYYY-MM-DD): plans the project with that date. */
  confirmDeadline: (messageId: string, deadline: string) => Promise<void>;
  /** "Cancelar" on the deadline form: the project is not planned and the chat is free again. */
  cancelDeadline: (messageId: string) => Promise<void>;
  /** The user edited "Depende de" on a plan card that still waits for Sim or Não. */
  setTaskDependencies: (messageId: string, step: number, dependsOn: number[]) => void;
  /**
   * "Replanejar" on a plan card that still waits for Sim or Não: the planner rewrites that step
   * from the user's comment and the new version replaces it. Rejects with the error to show on
   * the card; an aborted request (Cancelar) resolves without changing anything.
   */
  replanTask: (messageId: string, step: number, feedback: string, signal: AbortSignal) => Promise<void>;
  /** "Desfazer" after a replan: puts the previous version of the step back. */
  restoreTask: (messageId: string, task: ProjectTask) => void;
  stopGenerating: () => void;
  resetConversation: () => void;
  /** Opens the chat with the first-run questions (sleep, free time, calibration) when the profile lacks them. */
  beginOnboarding: (account: { email: string; name: string }) => Promise<void>;
}

// Kept outside the store: an AbortController is not serializable state.
let activeRequest: AbortController | null = null;

/**
 * What blocks typing right now: a question waiting for the Sim or Não buttons, or the deadline
 * form of the latest message (date or "Cancelar"). Null when the user can type.
 */
export const selectBlockedBy = (state: ChatState): "confirmation" | "card" | "deadline" | null => {
  const pending = state.messages.find((message) => message.confirmation === "pending");
  if (pending) return pending.confirmationForm ? "card" : "confirmation";
  return state.messages.at(-1)?.deadlineRequest?.status === "pending" ? "deadline" : null;
};

/** True while typing is blocked (see selectBlockedBy). */
export const selectAwaitingAnswer = (state: ChatState): boolean => selectBlockedBy(state) !== null;

/** Clears every pending step: the planner flow here and the Supervisor's "sim/não" on the backend. */
function startOver(): Promise<void> {
  resetProjectPlanner();
  return request<void>("/chat/reiniciar", { method: "POST" }).catch(() => undefined);
}

export const useChatStore = create<ChatState>()(
  persist(
    (set, get) => {
      const patchMessage = (id: string, patch: (message: ChatMessage) => Partial<ChatMessage>) =>
        set((state) => ({
          messages: state.messages.map((message) =>
            message.id === id ? { ...message, ...patch(message) } : message,
          ),
        }));

      /** Adds the user turn and an empty reply, then fills the reply from `open`. */
      async function exchange(
        content: string,
        open: (history: InferenceMessage[], modelId: ModelId, signal: AbortSignal) => AsyncGenerator<InferenceChunk>,
      ): Promise<boolean> {
        const modelId = get().selectedModelId;
        const now = new Date().toISOString();
        const userMessage: ChatMessage = {
          id: createId("msg"),
          role: "user",
          content,
          createdAt: now,
          status: "done",
        };
        const reply: ChatMessage = {
          id: createId("msg"),
          role: "assistant",
          content: "",
          createdAt: now,
          status: "streaming",
          modelId,
        };

        const history = [...get().messages, userMessage].map(({ role, content: body }) => ({
          role,
          content: body,
        }));
        set((state) => ({
          messages: [...state.messages, userMessage, reply],
          isGenerating: true,
        }));

        const controller = new AbortController();
        activeRequest = controller;

        try {
          for await (const chunk of open(history, modelId, controller.signal)) {
            if (chunk.type === "token") {
              patchMessage(reply.id, (message) => ({ content: message.content + chunk.value }));
            } else if (chunk.type === "calendar_action") {
              useCalendarStore.getState().applyAction(chunk.action);
              patchMessage(reply.id, (message) => ({
                calendarActions: [...(message.calendarActions ?? []), chunk.action],
              }));
            } else if (chunk.type === "status") {
              patchMessage(reply.id, () => ({ statusText: chunk.value }));
            } else if (chunk.type === "project_plan") {
              patchMessage(reply.id, () => ({ projectPlan: chunk.plan }));
            } else if (chunk.type === "confirmation_request") {
              patchMessage(reply.id, () => ({ confirmation: "pending", confirmationLabels: chunk.labels }));
            } else if (chunk.type === "confirmation_form") {
              patchMessage(reply.id, () => ({ confirmation: "pending", confirmationForm: chunk.form }));
            } else if (chunk.type === "quick_replies") {
              patchMessage(reply.id, () => ({ quickReplies: chunk.options }));
            } else if (chunk.type === "stop_option") {
              patchMessage(reply.id, () => ({ canStop: true }));
            } else if (chunk.type === "deadline_request") {
              patchMessage(reply.id, () => ({ deadlineRequest: { ...chunk.request, status: "pending" } }));
            } else if (chunk.type === "conversation_end") {
              patchMessage(reply.id, () => ({ endsConversation: true }));
              set({ conversationEnded: true });
            } else {
              patchMessage(reply.id, () => ({ suggestsManualPanel: true }));
            }
          }
          patchMessage(reply.id, () => ({ status: "done" }));
          return true;
        } catch (error) {
          if (isAbortError(error)) {
            patchMessage(reply.id, (message) => ({
              status: "done",
              content: message.content || "*Resposta interrompida.*",
            }));
            return true;
          }
          patchMessage(reply.id, (message) => ({
            status: "error",
            content:
              message.content ||
              (error instanceof ApiError
                ? error.message
                : "Não consegui gerar uma resposta agora. Verifique sua conexão e tente novamente."),
          }));
          return false;
        } finally {
          if (activeRequest === controller) activeRequest = null;
          set({ isGenerating: false });
        }
      }

      return {
        messages: [],
        selectedModelId: DEFAULT_MODEL_ID,
        isGenerating: false,
        isReplanning: false,
        conversationEnded: false,

        selectModel: (selectedModelId) => set({ selectedModelId }),

        async sendMessage(text) {
          const content = text.trim();
          if (!content || get().isGenerating || get().isReplanning || selectAwaitingAnswer(get())) return;

          // The Supervisor has no memory: once a request is settled, a new message is a new chat.
          // Waits for the backend reset so it cannot wipe what this new message asks for.
          if (get().conversationEnded) {
            set({ messages: [], conversationEnded: false });
            await startOver();
          }

          await exchange(content, (history, modelId, signal) =>
            inferenceService.streamChat(
              { modelId, systemPrompt: SYSTEM_PROMPT, messages: history },
              signal,
            ),
          );
        },

        async answerConfirmation(messageId, confirmed, values) {
          const question = get().messages.find((message) => message.id === messageId);
          if (get().isGenerating || get().isReplanning || question?.confirmation !== "pending") return;
          const card = question.confirmationForm;

          // Marked before the request: a double click cannot answer twice.
          patchMessage(messageId, (message) => ({
            confirmation: "answered",
            ...(message.confirmationForm
              ? { confirmationForm: { ...message.confirmationForm, answer: { confirmed, values } } }
              : {}),
          }));
          const labels = card
            ? card.acao === "criar"
              ? { yes: "Agendar", no: "Cancelar" }
              : { yes: "Confirmar", no: "Cancelar" }
            : (question.confirmationLabels ?? { yes: "Sim", no: "Não" });
          const label = confirmed ? labels.yes : labels.no;
          const delivered = await exchange(label, (_history, _modelId, signal) =>
            inferenceService.confirm(confirmed, signal, values),
          );
          // The request failed: bring the buttons back so the student can try again.
          if (!delivered) {
            patchMessage(messageId, (message) => ({
              confirmation: "pending",
              ...(message.confirmationForm
                ? { confirmationForm: { ...message.confirmationForm, answer: undefined } }
                : {}),
            }));
          }
        },

        async confirmDeadline(messageId, deadline) {
          const form = get().messages.find((message) => message.id === messageId)?.deadlineRequest;
          if (get().isGenerating || form?.status !== "pending") return;

          // Marked before the request: a double click cannot plan twice.
          patchMessage(messageId, (message) => ({
            deadlineRequest: { ...message.deadlineRequest!, status: "confirmed", confirmed: deadline },
          }));
          const delivered = await exchange(
            `Prazo de entrega: ${formatLongDate(`${deadline}T12:00:00`)}`,
            (_history, modelId, signal) => planWithDeadline(form.id, deadline, modelId, signal),
          );
          // The request failed: bring the form back so the student can send it again.
          if (!delivered) {
            patchMessage(messageId, (message) => ({
              deadlineRequest: { ...message.deadlineRequest!, status: "pending", confirmed: undefined },
            }));
          }
        },

        async cancelDeadline(messageId) {
          const form = get().messages.find((message) => message.id === messageId)?.deadlineRequest;
          if (get().isGenerating || form?.status !== "pending") return;

          patchMessage(messageId, (message) => ({
            deadlineRequest: { ...message.deadlineRequest!, status: "cancelled" },
          }));
          await exchange("Cancelar", () => cancelDeadlineRequest(form.id));
        },

        setTaskDependencies(messageId, step, dependsOn) {
          const message = get().messages.find((item) => item.id === messageId);
          if (get().isGenerating || get().isReplanning) return;
          if (message?.confirmation !== "pending" || !message.projectPlan) return;
          // The planner keeps the plan that "Sim" sends; the message keeps what the card shows.
          const plan = updatePendingDependencies(step, dependsOn);
          if (plan) patchMessage(messageId, () => ({ projectPlan: plan }));
        },

        async replanTask(messageId, step, feedback, signal) {
          const message = get().messages.find((item) => item.id === messageId);
          const plan = pendingPlan();
          if (get().isGenerating || get().isReplanning) {
            throw new ApiError("Aguarde a resposta anterior terminar.", "Busy");
          }
          if (message?.confirmation !== "pending" || !message.projectPlan || !plan) {
            throw new ApiError("Este plano não pode mais ser alterado.", "PlanSettled");
          }

          set({ isReplanning: true });
          try {
            const task = await projectService.replanStep(plan, step, feedback.trim(), get().selectedModelId, signal);
            const updated = replacePendingTask(task);
            if (!updated) throw new ApiError("Este plano não pode mais ser alterado.", "PlanSettled");
            patchMessage(messageId, () => ({ projectPlan: updated }));
          } catch (error) {
            if (isAbortError(error)) return;
            throw error instanceof ApiError
              ? error
              : new ApiError("Não consegui replanejar a etapa agora. Tente de novo.");
          } finally {
            set({ isReplanning: false });
          }
        },

        restoreTask(messageId, task) {
          const message = get().messages.find((item) => item.id === messageId);
          if (get().isGenerating || get().isReplanning || message?.confirmation !== "pending") return;
          const plan = replacePendingTask(task);
          if (plan) patchMessage(messageId, () => ({ projectPlan: plan }));
        },

        stopGenerating() {
          activeRequest?.abort();
        },

        async beginOnboarding(account) {
          const greeting = await startOnboarding(account);
          if (!greeting || get().messages.length > 0) return;
          const message: ChatMessage = {
            id: createId("msg"),
            role: "assistant",
            content: greeting,
            createdAt: new Date().toISOString(),
            status: "done",
            quickReplies: onboardingQuickReplies(),
            canStop: onboardingCanStop(),
          };
          set({ messages: [message] });
        },

        resetConversation() {
          activeRequest?.abort();
          void startOver();
          set({ messages: [], isGenerating: false, isReplanning: false, conversationEnded: false });
          // Questions still unanswered: ask them again in the new, empty thread.
          const account = pendingOnboarding();
          if (account) void get().beginOnboarding(account).catch(() => undefined);
        },
      };
    },
    {
      name: "destrava:chat",
      // Only the model preference survives reloads; the thread is session-scoped.
      partialize: ({ selectedModelId }) => ({ selectedModelId }),
      skipHydration: true,
    },
  ),
);
