import type { DriveStep, HookOpts, PopoverDOM } from "driver.js";

type AgendaTutorialFrame = {
  image: string;
  width: number;
  height: number;
  imagePosition?: "top" | "bottom";
  alt: string;
  caption: string;
  highlight?: [left: number, top: number, width: number, height: number];
};

// The highlight bounds use pixels from the visible screenshot area.
const frames: AgendaTutorialFrame[] = [
  {
    image: "abrir", width: 501, height: 64,
    alt: "Barra do chat com o ícone de calendário e o botão Agenda.",
    caption: "O botão Agenda, no topo do chat, abre o painel. As capturas usam agendamentos de exemplo.",
    highlight: [16, 12, 129, 40],
  },
  {
    image: "lista", width: 416, height: 365,
    alt: "Painel Agenda com uma sessão de estudo manual e uma etapa do plano, em dias diferentes.",
    caption: "A lista agrupa os agendamentos por dia e indica se são manuais ou de um plano. Use Novo agendamento para criar um compromisso.",
    highlight: [21, 85, 374, 40],
  },
  {
    image: "criar", width: 416, height: 734,
    alt: "Formulário de criação preenchido com Reunião de equipe, das 16h às 17h, na Sala 2.",
    caption: "Preencha o título, a data e os horários. A descrição e a localização são opcionais. Criar agendamento salva o compromisso e abre os detalhes. Cancelar volta à lista.",
    highlight: [235, 677, 160, 40],
  },
  {
    image: "abrir-detalhes", width: 416, height: 329,
    alt: "Lista da Agenda com a linha Reunião de equipe destacada na terça-feira, das 16h às 17h.",
    caption: "Abra Agenda no topo do chat, encontre o dia e selecione a linha do compromisso. No exemplo, Reunião de equipe abre Detalhes do agendamento.",
    highlight: [21, 243, 374, 66],
  },
  {
    image: "detalhes", width: 416, height: 317, imagePosition: "bottom",
    alt: "Parte inferior dos detalhes da reunião, com o botão Abrir no Google Agenda destacado abaixo do status Sincronizado.",
    caption: "No fim dos detalhes, Abrir no Google Agenda abre o mesmo compromisso no calendário do Google, em uma nova aba. O botão aparece quando o agendamento tem um link.",
    highlight: [21, 257, 374, 40],
  },
  {
    image: "detalhes", width: 416, height: 352, imagePosition: "top",
    alt: "Cabeçalho dos detalhes da reunião com a data, os horários, a duração e os três pontos destacados.",
    caption: "Na parte de cima dos detalhes ficam a data, os horários e a duração. Os três pontos abrem as opções de editar e excluir o agendamento.",
    highlight: [327, 15, 36, 36],
  },
  {
    image: "menu-editar", width: 416, height: 166,
    alt: "Menu aberto com as opções Editar agendamento e Excluir agendamento.",
    caption: "Editar agendamento abre o formulário com os dados do compromisso.",
    highlight: [146, 66, 210, 40],
  },
  {
    image: "editar", width: 416, height: 623,
    alt: "Formulário de edição da Reunião de equipe com novo horário das 17h30 às 18h30.",
    caption: "Neste exemplo, o novo horário é das 17h30 às 18h30. Salvar alterações atualiza o compromisso e volta aos detalhes.",
    highlight: [247, 567, 148, 40],
  },
  {
    image: "editado", width: 416, height: 669,
    alt: "Detalhes da reunião com horário atualizado para 17h30–18h30.",
    caption: "Os detalhes mostram o novo horário. O menu dos três pontos pode ser aberto novamente para acessar outras ações.",
    highlight: [327, 15, 36, 36],
  },
  {
    image: "menu-editar", width: 416, height: 166,
    alt: "Menu de ações aberto com Excluir agendamento abaixo da opção Editar.",
    caption: "Excluir agendamento abre a confirmação de remoção.",
    highlight: [146, 106, 210, 40],
  },
  {
    image: "excluir", width: 448, height: 398,
    alt: "Janela de confirmação da exclusão com o título e o horário do agendamento.",
    caption: "A confirmação mostra qual compromisso será removido. Você pode consultar os dados enviados à API, cancelar ou confirmar em Excluir agendamento.",
    highlight: [250, 341, 173, 40],
  },
  {
    image: "lista", width: 416, height: 365,
    alt: "Agenda sem a reunião excluída, com a etapa Preparar apresentação na lista.",
    caption: "A reunião saiu da lista. Preparar apresentação é uma etapa do plano e pode ser aberta como qualquer agendamento.",
    highlight: [21, 279, 374, 66],
  },
  {
    image: "etapa", width: 416, height: 289,
    alt: "Detalhes de Preparar apresentação com o botão verde Marcar como concluída.",
    caption: "Marcar como concluída abre o registro de tempo de uma etapa do plano.",
    highlight: [21, 225, 374, 44],
  },
  {
    image: "concluir", width: 448, height: 444,
    alt: "Confirmação de conclusão com os campos Horas e Minutos preenchidos com 1 e 15.",
    caption: "Informe as horas e os minutos. Sim, concluí confirma o tempo, e Ainda não fecha a janela.",
    highlight: [286, 387, 137, 40],
  },
  {
    image: "concluida", width: 416, height: 294,
    alt: "Etapa com o status Tarefa concluída e o tempo gasto de 1h15.",
    caption: "O tempo gasto aparece junto do status de conclusão. A seta no cabeçalho volta à lista.",
    highlight: [13, 15, 36, 36],
  },
  {
    image: "fechar", width: 416, height: 365,
    alt: "Lista da Agenda com um ícone de confirmação ao lado da etapa concluída.",
    caption: "A etapa continua na agenda com uma marca de conclusão. O X fecha o painel.",
    highlight: [367, 15, 36, 36],
  },
  {
    image: "abrir", width: 501, height: 64,
    alt: "Barra do chat após fechar o painel da Agenda.",
    caption: "O painel foi fechado e o chat voltou a ocupar a tela.",
  },
];

const agendaNextLabel = "Passo a passo da agenda";

function renderAgendaFrame({ description, nextButton }: PopoverDOM, index: number) {
  const frame = frames[index];
  const caption = document.createElement("p");
  caption.className = "chat-tutorial-agenda-caption";
  caption.textContent = frame.caption;

  const counter = document.createElement("p");
  counter.className = "chat-tutorial-agenda-counter";
  counter.textContent = `Etapa ${index + 1} de ${frames.length}`;

  const figure = document.createElement("figure");
  figure.className = "chat-tutorial-agenda-screen";
  const image = document.createElement("img");
  image.width = frame.width;
  image.height = frame.height;
  image.alt = frame.alt;
  if (frame.imagePosition) {
    image.style.aspectRatio = `${frame.width} / ${frame.height}`;
    image.style.objectFit = "cover";
    image.style.objectPosition = frame.imagePosition;
  }
  image.src = `/tutorial/agenda/${frame.image}.webp`;
  figure.append(image);

  if (frame.highlight) {
    const [left, top, width, height] = frame.highlight;
    const highlight = document.createElement("span");
    highlight.className = "chat-tutorial-agenda-highlight";
    highlight.setAttribute("aria-hidden", "true");
    highlight.style.left = `${(left / frame.width) * 100}%`;
    highlight.style.top = `${(top / frame.height) * 100}%`;
    highlight.style.width = `${(width / frame.width) * 100}%`;
    highlight.style.height = `${(height / frame.height) * 100}%`;
    figure.append(highlight);
  }

  description.replaceChildren(caption, counter, figure);
  description.scrollTop = 0;
  nextButton.textContent = index === frames.length - 1 ? "Concluir" : agendaNextLabel;
}

export function createAgendaTutorialStep(
  configurePopover: (popover: PopoverDOM, options: HookOpts) => void,
): DriveStep {
  let frameIndex = 0;

  const goToFrame = (index: number, { state, driver }: HookOpts) => {
    if (!state.popover) return;
    frameIndex = index;
    renderAgendaFrame(state.popover, frameIndex);
    driver.refresh();
  };

  return {
    element: '[data-tutorial="agenda"]',
    popover: {
      title: "Agenda",
      description: "Demonstração com agendamentos de exemplo.",
      popoverClass: "chat-tutorial chat-tutorial-agenda",
      doneBtnText: agendaNextLabel,
      side: "bottom",
      align: "end",
      onPopoverRender(popover, options) {
        configurePopover(popover, options);
        popover.description.setAttribute("aria-live", "polite");
        popover.description.tabIndex = 0;
        frameIndex = 0;
        renderAgendaFrame(popover, frameIndex);
      },
      onDoneClick(_element, _step, options) {
        if (frameIndex === frames.length - 1) options.driver.moveNext();
        else goToFrame(frameIndex + 1, options);
      },
      onPrevClick(_element, _step, options) {
        if (frameIndex === 0) options.driver.movePrevious();
        else goToFrame(frameIndex - 1, options);
      },
    },
  };
}
