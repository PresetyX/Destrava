import { driver, type Config, type Driver, type DriveStep, type PopoverDOM } from "driver.js";
import { useCallback, useEffect, useRef } from "react";
import { useChatStore } from "@/store/chat-store";
import { createAgendaTutorialStep } from "./agenda-tutorial";

/**
 * Guided tour of the chat (driver.js). It opens by itself at the end of every initial profile
 * setup (the onboarding asks for it with the "start_tutorial" chunk) and from "Rever tutorial"
 * in the account menu. Every step has "Pular etapa" (next step) and "Pular tutorial" (closes it).
 */

/** Hook given to onPopoverRender: the footer gets "Pular etapa" and the corner "Pular tutorial". */
export function configureTutorialPopover(popover: PopoverDOM, { driver: tour }: { driver: Driver }) {
  const { closeButton, wrapper, footerButtons, previousButton } = popover;
  closeButton.textContent = "Pular tutorial";
  closeButton.setAttribute("aria-label", "Pular tutorial");
  wrapper.setAttribute("aria-modal", "true");

  const skip = document.createElement("button");
  skip.type = "button";
  skip.className = "chat-tutorial-skip-step";
  const last = !tour.hasNextStep();
  skip.textContent = "Pular etapa";
  skip.addEventListener("click", () => (last ? tour.destroy() : tour.moveNext()));
  // On the last step "Pular etapa" would only close: "Pular tutorial" already does that.
  if (!last) footerButtons.parentElement?.insertBefore(skip, footerButtons);
  // "Voltar" has nothing to go back to on the first step.
  if (tour.isFirstStep()) previousButton.style.display = "none";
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
        title: "Respostas do Destrava",
        description:
          "É aqui que aparecem as <strong>respostas do Destrava</strong>: os planos, as consultas à agenda e os cartões para você conferir e confirmar antes de qualquer mudança.",
        side: "bottom",
        align: "center",
      },
    },
    {
      element: '[data-tutorial="project"]',
      popover: {
        title: "O que você pode pedir",
        description:
          "Escreva aqui o seu pedido. O Destrava consegue:" +
          '<ul class="chat-tutorial-list">' +
          "<li><strong>Planejar um projeto</strong> até o prazo, dividido em etapas, e encaixar na sua agenda</li>" +
          "<li><strong>Ver</strong> seus horários livres e compromissos: “Quais horários livres eu tenho amanhã?”</li>" +
          "<li><strong>Agendar</strong> um compromisso: “Marque estudar cálculo amanhã das 14h às 16h”</li>" +
          "<li><strong>Editar</strong> um evento: “Mude a reunião de sexta para das 16h às 17h”</li>" +
          "<li><strong>Excluir</strong> um evento: “Exclua a reunião de sexta às 10h”</li>" +
          "</ul>",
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
        description: "No menu da conta, ajuste seus horários de sono e de tempo livre, calibre os story points ou clique em Rever tutorial para ver este passo a passo de novo.",
        side: "bottom",
        align: "end",
      },
    },
    createAgendaTutorialStep(configureTutorialPopover),
  ];
}

/** Returns the function that opens the tour (menu "Rever tutorial"). */
export function useChatTutorial(enabled: boolean) {
  const driverRef = useRef<Driver | null>(null);
  // Bumped by the onboarding at the end of an initial profile setup.
  const tutorialRequests = useChatStore((state) => state.tutorialRequests);

  const openTutorial = useCallback(() => {
    if (!enabled || driverRef.current?.isActive()) return;
    const chat = document.querySelector('[data-tutorial="chat"]');
    if (!chat) return;

    const previouslyFocused = document.activeElement;
    function handleEscape(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      // Keep Escape from reaching the Agenda drawer beneath the tutorial.
      event.preventDefault();
      event.stopPropagation();
      tour.destroy();
    }

    const config: Config = {
      steps: getSteps(chat),
      animate: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      scrollIntoView: false,
      overlayOpacity: 0.72,
      overlayClickBehavior: "none",
      stageRadius: 16,
      stagePadding: 6,
      disableActiveInteraction: true,
      popoverClass: "chat-tutorial",
      showProgress: true,
      progressText: "Passo {{current}} de {{total}}",
      prevBtnText: "Voltar",
      nextBtnText: "Próximo",
      doneBtnText: "Concluir",
      closeBtnLabel: "Pular tutorial",
      onPopoverRender: (popover, options) => configureTutorialPopover(popover, options),
      onDestroyed: () => {
        window.removeEventListener("keydown", handleEscape, true);
        driverRef.current = null;
        if (previouslyFocused instanceof HTMLElement && previouslyFocused.isConnected) {
          previouslyFocused.focus({ preventScroll: true });
        }
      },
    };
    const tour: Driver = driver(config);
    driverRef.current = tour;
    window.addEventListener("keydown", handleEscape, true);
    tour.drive();
  }, [enabled]);

  // End of an initial profile setup: open the tour once the "Tudo pronto!" message is on screen.
  useEffect(() => {
    if (!enabled || tutorialRequests === 0) return;
    const timer = window.setTimeout(openTutorial, 600);
    return () => window.clearTimeout(timer);
  }, [enabled, tutorialRequests, openTutorial]);

  useEffect(() => () => driverRef.current?.destroy(), []);

  return openTutorial;
}
