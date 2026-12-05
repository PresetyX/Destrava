import { create } from "zustand";
import { persist } from "zustand/middleware";
import { SYSTEM_PROMPT } from "@/lib/assistant-rules";
import { createId } from "@/lib/format";
import { DEFAULT_MODEL_ID } from "@/lib/models";
import type { ChatMessage, ModelId } from "@/lib/types";
import { ApiError, isAbortError, request } from "@/services/http";
import {
  answerAllDayAuthorization,
  describeAllDayChoice,
  resetProjectPlanner,
  updatePendingDependencies,
} from "@/services/project-planner";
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
  /** The last reply settled the request: the next message starts a fresh conversation. */
  conversationEnded: boolean;
  selectModel: (modelId: ModelId) => void;
  sendMessage: (text: string) => Promise<void>;
  /** A click on Sim or Não below the assistant message that asked the question. */
  answerConfirmation: (messageId: string, confirmed: boolean) => Promise<void>;
  /** The days released on the busy-day picker of a plan ([] = none). */
  answerAllDay: (messageId: string, days: string[]) => Promise<void>;
  /** The user edited "Depende de" on a plan card that still waits for Sim or Não. */
  setTaskDependencies: (messageId: string, step: number, dependsOn: number[]) => void;
  stopGenerating: () => void;
  resetConversation: () => void;
  /** Opens the chat with the first-run questions (sleep, free time, calibration) when the profile lacks them. */
  beginOnboarding: (account: { email: string; name: string }) => Promise<void>;
}

// Kept outside the store: an AbortController is not serializable state.
let activeRequest: AbortController | null = null;

/** True while a question waits for the Sim or Não buttons: typing is blocked meanwhile. */
export const selectAwaitingAnswer = (state: ChatState): boolean =>
  state.messages.some((message) => message.confirmation === "pending");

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
            } else if (chunk.type === "all_day_request") {
              // Answered on the day picker; "pending" also blocks typing meanwhile.
              patchMessage(reply.id, () => ({ confirmation: "pending", allDayRequest: chunk.request }));
            } else if (chunk.type === "quick_replies") {
              patchMessage(reply.id, () => ({ quickReplies: chunk.options }));
            } else if (chunk.type === "stop_option") {
              patchMessage(reply.id, () => ({ canStop: true }));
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
        conversationEnded: false,

        selectModel: (selectedModelId) => set({ selectedModelId }),

        async sendMessage(text) {
          const content = text.trim();
          if (!content || get().isGenerating || selectAwaitingAnswer(get())) return;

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

        async answerConfirmation(messageId, confirmed) {
          const question = get().messages.find((message) => message.id === messageId);
          if (get().isGenerating || question?.confirmation !== "pending") return;

          // Marked before the request: a double click cannot answer twice.
          patchMessage(messageId, () => ({ confirmation: "answered" }));
          const labels = question.confirmationLabels;
          const said = confirmed ? (labels?.yes ?? "Sim") : (labels?.no ?? "Não");
          const delivered = await exchange(said, (_history, _modelId, signal) =>
            inferenceService.confirm(confirmed, signal),
          );
          // The request failed: bring the buttons back so the student can try again.
          if (!delivered) patchMessage(messageId, () => ({ confirmation: "pending" }));
        },

        async answerAllDay(messageId, days) {
          const question = get().messages.find((message) => message.id === messageId);
          if (get().isGenerating || question?.confirmation !== "pending" || !question.allDayRequest) return;

          patchMessage(messageId, () => ({ confirmation: "answered", allDayChoice: days }));
          const delivered = await exchange(describeAllDayChoice(days), (_history, _modelId, signal) =>
            answerAllDayAuthorization(days, signal),
          );
          if (!delivered) patchMessage(messageId, () => ({ confirmation: "pending", allDayChoice: undefined }));
        },

        setTaskDependencies(messageId, step, dependsOn) {
          const message = get().messages.find((item) => item.id === messageId);
          if (get().isGenerating || message?.confirmation !== "pending" || !message.projectPlan) return;
          // The planner keeps the plan that "Sim" sends; the message keeps what the card shows.
          const plan = updatePendingDependencies(step, dependsOn);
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
          set({ messages: [], isGenerating: false, conversationEnded: false });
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
