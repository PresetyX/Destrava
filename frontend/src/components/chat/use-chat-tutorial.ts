import { driver, type Driver, type DriveStep, type PopoverDOM } from "driver.js";
import { useCallback, useEffect, useRef } from "react";
import type { User } from "@/lib/types";
import { profileService } from "@/services/profile-service";
import { createAgendaTutorialStep } from "./agenda-tutorial";

const seenWithoutStorage = new Set<string>();

function hasSeenTutorial(key: string) {
  if (seenWithoutStorage.has(key)) return true;
  try {
    return localStorage.getItem(key) === "1";
  } catch {
    return false;
  }
}

function rememberTutorial(key: string) {
  try {
    localStorage.setItem(key, "1");
  } catch {
    // Keep a manual opening from racing the automatic opening in this tab.
    seenWithoutStorage.add(key);
  }
}

function configureTutorialPopover({ closeButton, wrapper }: PopoverDOM) {
  closeButton.textContent = "Pular tutorial";
  wrapper.setAttribute("aria-modal", "true");
}

function getSteps(chat: Element): DriveStep[] {
  const chatBounds = chat.getBoundingClientRect();
  const visiblePlan = Array.from(chat.querySelectorAll('[data-tutorial="plan"]')).findLast((heading) => {
    const bounds = heading.getBoundingClientRect();
    return bounds.height > 0 && bounds.top >= chatBounds.top && bounds.bottom <= chatBounds.bottom;
  });

  return [
    {
      element: chat,
      popover: {
        title: "Chat",
        description: "Acompanhe as respostas do Destrava aqui. Você pode perguntar sobre horários livres e pedir ajuda para organizar seus compromissos.",
        side: "bottom",
        align: "center",
      },
    },
    {
      element: '[data-tutorial="project"]',
      popover: {
        title: "Criação de projetos",
        description: "Para começar um projeto, conte ao Destrava o que você quer criar, quais funcionalidades precisa e até quando quer terminar.",
        side: "top",
        align: "center",
      },
    },
    {
      element: visiblePlan ?? chat,
      popover: {
        title: "Plano do projeto",
        description:
          "O plano aparece na conversa. Confira as etapas e o esforço estimado em story points. Você pode ajustar as dependências antes de confirmar o plano e agendar." +
          (visiblePlan ? "" : '<p class="chat-tutorial-example"><strong>Exemplo de etapa</strong><br>Criar a tela inicial · 2 story points</p>'),
        side: "bottom",
        align: "center",
      },
    },
    {
      element: '[data-tutorial="settings"]',
      popover: {
        title: "Configurações",
        description: "No menu da conta, ajuste seus horários de sono e de tempo livre, calibre os story points ou abra o tutorial novamente.",
        side: "bottom",
        align: "end",
      },
    },
    createAgendaTutorialStep(configureTutorialPopover),
  ];
}

export function useChatTutorial(user: Pick<User, "id" | "email"> | null) {
  const driverRef = useRef<Driver | null>(null);
  const email = user?.email;
  const storageKey = user ? `destrava:chat-tutorial:${user.id}` : null;

  const openTutorial = useCallback(() => {
    if (!storageKey || driverRef.current?.isActive()) return false;
    const chat = document.querySelector('[data-tutorial="chat"]');
    if (!chat) return false;

    const previouslyFocused = document.activeElement;
    function handleEscape(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      // Keep Escape from reaching the Agenda drawer beneath the tutorial.
      event.preventDefault();
      event.stopPropagation();
      tour.destroy();
    }

    const tour: Driver = driver({
      steps: getSteps(chat),
      animate: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      scrollIntoView: false,
      overlayOpacity: 0.72,
      overlayClickBehavior: "none",
      stageRadius: 12,
      stagePadding: 6,
      disableActiveInteraction: true,
      popoverClass: "chat-tutorial",
      showProgress: true,
      progressText: "Passo {{current}} de {{total}}",
      prevBtnText: "Voltar",
      nextBtnText: "Próximo",
      doneBtnText: "Concluir",
      closeBtnLabel: "Pular tutorial",
      onPopoverRender: configureTutorialPopover,
      onDestroyed: () => {
        window.removeEventListener("keydown", handleEscape, true);
        driverRef.current = null;
        if (previouslyFocused instanceof HTMLElement && previouslyFocused.isConnected) {
          previouslyFocused.focus({ preventScroll: true });
        }
      },
    });
    driverRef.current = tour;
    window.addEventListener("keydown", handleEscape, true);
    tour.drive();
    rememberTutorial(storageKey);
    return true;
  }, [storageKey]);

  useEffect(() => {
    if (!email || !storageKey) return;
    let cancelled = false;
    const frame = requestAnimationFrame(() => {
      // Import the browser's existing record before deciding on automatic playback.
      void profileService.registerTutorial(email, hasSeenTutorial(storageKey))
        .then(({ exibir }) => {
          if (!cancelled && exibir && !hasSeenTutorial(storageKey)) openTutorial();
        })
        .catch(() => {
          // Automatic playback requires a decision from the account's profile.
        });
    });

    return () => {
      cancelled = true;
      cancelAnimationFrame(frame);
      driverRef.current?.destroy();
    };
  }, [email, openTutorial, storageKey]);

  return useCallback(() => {
    if (email && openTutorial()) {
      void profileService.registerTutorial(email, true).catch(() => {
        // The browser record can be imported on the next visit.
      });
    }
  }, [email, openTutorial]);
}
