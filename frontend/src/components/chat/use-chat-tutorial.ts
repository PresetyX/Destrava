import { driver, type Driver, type DriveStep } from "driver.js";
import { useCallback, useEffect, useRef } from "react";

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
    // Keep automatic playback to once in this tab if storage is unavailable.
    seenWithoutStorage.add(key);
  }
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
      element: '[data-tutorial="agenda"]',
      popover: {
        title: "Agenda",
        description: `
          <p>Abra a <strong>Agenda</strong> para ver seus agendamentos por dia. Use <strong>Novo agendamento</strong> para criar um compromisso.</p>
          <ul class="chat-tutorial-instructions">
            <li>Selecione um agendamento para ver a data, o início, o término, a duração e a descrição. Nas etapas de um plano, a descrição pode trazer objetivo, entregáveis e dependências.</li>
            <li>Abra os <strong>três pontos (⋯)</strong> no canto superior direito dos detalhes e escolha <strong>Editar agendamento</strong> ou <strong>Excluir agendamento</strong>.</li>
            <li>Ao terminar uma etapa do plano, clique em <strong>Marcar como concluída</strong>, informe o tempo gasto e confirme em <strong>Sim, concluí</strong>.</li>
          </ul>
        `,
        side: "bottom",
        align: "end",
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
  ];
}

export function useChatTutorial(userId: string | undefined) {
  const driverRef = useRef<Driver | null>(null);
  const storageKey = userId ? `destrava:chat-tutorial:${userId}` : null;

  const showTutorial = useCallback(() => {
    if (!storageKey || driverRef.current?.isActive()) return;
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
      onPopoverRender: ({ closeButton, wrapper }) => {
        closeButton.textContent = "Pular tutorial";
        wrapper.setAttribute("aria-modal", "true");
      },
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
  }, [storageKey]);

  useEffect(() => {
    if (!storageKey) return;
    const frame = hasSeenTutorial(storageKey) ? null : requestAnimationFrame(showTutorial);

    return () => {
      if (frame !== null) cancelAnimationFrame(frame);
      driverRef.current?.destroy();
    };
  }, [showTutorial, storageKey]);

  return showTutorial;
}
