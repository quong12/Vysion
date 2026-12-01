const ui = Object.fromEntries([
  'history', 'new-chat', 'title', 'model', 'refresh-models', 'model-status',
  'thread', 'messages', 'compose', 'message', 'send', 'chat-status',
  'memory-mode', 'reset-memory-scope',
  'open-memory', 'memory-dialog', 'memory-status', 'memory-list', 'memory-confirm',
  'memory-target', 'cancel-retract', 'confirm-retract',
  'show-withdrawn', 'retract-tests',
  'proposal-panel', 'proposal-list', 'proposal-status', 'proposal-queue', 'proposal-failures',
  'process-proposal', 'more-proposals',
  'delete-dialog', 'delete-target', 'delete-confirm', 'confirm-delete',
].map((id) => [id, document.getElementById(id)]));

let active = null;
let conversations = [];
let busy = false;
let loadingModels = false;
let composingMessage = false;
let selectedMemory = null;
const selectedTests = new Map();
let retracting = false;
let selectedConversationToDelete = null;
let proposalBefore = null;
let workingOnProposals = false;

async function request(path, options = {}) {
  const response = await fetch(`/api${path}`, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : 'La requête a échoué.');
    error.status = response.status;
    throw error;
  }
  return data;
}

function post(path, body) {
  return request(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Double-Numerique': 'chat'},
    body: JSON.stringify(body),
  });
}

function notice(element, text = '', error = false) {
  element.textContent = text;
  element.toggleAttribute('data-error', error);
}

function updateControls() {
  ui['new-chat'].disabled = busy;
  ui['open-memory'].disabled = busy;
  ui['refresh-models'].disabled = busy || loadingModels;
  ui.model.disabled = busy || loadingModels || !ui.model.value;
  ui.send.disabled = busy || loadingModels || !ui.model.value || !ui.message.value.trim();
  ui['reset-memory-scope'].disabled = busy;
  ui.message.readOnly = busy;
  for (const button of ui.history.querySelectorAll('button')) button.disabled = busy;
  for (const button of ui.messages.querySelectorAll('.continue-answer, .preference-option')) {
    button.disabled = busy || loadingModels || !ui.model.value;
  }
}

function renderHistory() {
  ui.history.replaceChildren();
  if (!conversations.length) {
    const empty = document.createElement('p');
    empty.className = 'history-empty';
    empty.textContent = 'Aucune conversation';
    ui.history.append(empty);
  }
  for (const item of conversations) {
    const row = document.createElement('div');
    row.className = 'history-row';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'history-item';
    button.textContent = item.title || `Conversation ${item.id}`;
    button.title = button.textContent;
    if (item.id === active) button.setAttribute('aria-current', 'true');
    button.addEventListener('click', () => run(async () => {
      await openConversation(item.id);
      ui.message.value = '';
    }, 'Impossible d’ouvrir cette conversation.'));
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'history-delete';
    remove.textContent = 'Supprimer';
    remove.setAttribute('aria-label', `Supprimer la conversation « ${button.textContent} »`);
    remove.addEventListener('click', () => {
      selectedConversationToDelete = item.id;
      ui['delete-target'].textContent = button.textContent;
      ui['delete-dialog'].showModal();
    });
    row.append(button, remove);
    ui.history.append(row);
  }
  const current = conversations.find((item) => item.id === active);
  ui.title.textContent = current?.title || 'Conversation';
  updateControls();
}

function appendSource(parent, memory, label = 'Voir le message source', openInChat = false) {
  const source = document.createElement('a');
  source.className = 'memory-source';
  source.href = '?conversation=' + memory.source_conversation_id + '&message=' + memory.source_message_id;
  source.textContent = label;
  if (openInChat) {
    source.addEventListener('click', (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      run(async () => {
        await openConversation(memory.source_conversation_id, memory.source_message_id);
        ui.message.value = '';
      }, 'Impossible d’ouvrir le message source.');
    });
  }
  parent.append(source);
}

function renderMessages(messages, scope) {
  const fiction = scope === 'fiction';
  const citation = scope === 'reported_next';
  notice(ui['memory-mode'], fiction ? 'Mode fiction actif · Capture personnelle suspendue.' :
    citation ? 'Mode citation actif · Capture personnelle suspendue.' : '');
  ui['reset-memory-scope'].hidden = !fiction && !citation;
  ui['reset-memory-scope'].textContent = fiction ? 'Quitter le mode fiction' : 'Annuler le mode citation';
  ui.messages.replaceChildren();
  if (!messages.length) {
    const empty = document.createElement('div');
    const heading = document.createElement('strong');
    empty.className = 'empty';
    heading.textContent = 'À vous la parole';
    empty.append(heading, 'Choisissez un modèle et envoyez un message.');
    ui.messages.append(empty);
  }
  const proposal = messages.at(-2)?.preference_options;
  for (const message of messages) {
    const turn = document.createElement('article');
    const label = document.createElement('h2');
    const content = document.createElement('p');
    if (message.role === 'user') turn.classList.add('user');
    turn.classList.add('turn');
    turn.id = `message-${message.id}`;
    turn.tabIndex = -1;
    label.textContent = message.role === 'user' ? 'Vous' :
      message.reply_kind === 'application' ? 'Application' :
      message.reply_kind === 'model' ? 'Réponse du modèle' : 'Double Numérique';
    content.textContent = message.content;
    turn.append(label, content);
    if (message.memory_events) {
      const memory = document.createElement('div');
      memory.className = 'memory-operation';
      if (message.memory_scope === 'fiction' || message.memory_scope === 'fiction_turn') {
        memory.textContent = 'Fiction · Aucune opération mémoire';
      } else if (message.memory_scope === 'reported' || message.memory_scope === 'reported_next') {
        memory.textContent = 'Citation · Aucune opération mémoire';
      } else if (!message.memory_events.length) {
        memory.textContent = 'Aucune opération mémoire';
      } else {
        const labels = {
          current: 'préférence active', historical: 'préférence historique',
          conflicted: 'conflit enregistré', uncertain: 'préférence incertaine',
          corroborated: 'attestation liée', retracted: 'préférence retirée',
        };
        const changes = message.memory_events.map((event) =>
          `#${event.candidate_id} · ${labels[event.status] ?? event.status}`);
        memory.textContent = 'Mémoire SQLite · ' + changes.join(' / ');
      }
      turn.append(memory);
    }
    if (message.memory_retracted) {
      const state = document.createElement('p');
      state.className = 'memory-retracted';
      state.textContent = 'Souvenir retiré ou source indisponible';
      turn.append(state);
    }
    if (message.memory_sources) {
      const sources = [...new Map(message.memory_sources.map((source) => [source.source_message_id, source])).values()];
      const label = message.reply_kind === 'model' ? 'Déclaration fournie au modèle' : 'Voir le message source';
      sources.forEach((source, index) => appendSource(
        turn, source, sources.length === 1 ? label : label + ' ' + (index + 1), true,
      ));
    } else if (message.source_message_id && message.source_conversation_id) {
      appendSource(turn, message, message.reply_kind === 'model' ? 'Déclaration fournie au modèle' : 'Voir le message source', true);
    }
    if (message === messages.at(-1) && message.role === 'assistant' && proposal?.length) {
      const choices = document.createElement('div');
      choices.className = 'preference-options';
      for (const option of proposal) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'preference-option';
        button.textContent = option.label;
        button.addEventListener('click', () => {
          ui.message.value = option.message;
          updateControls();
          ui.message.focus();
        });
        choices.append(button);
      }
      turn.append(choices);
    }
    if (message.done_reason === 'length' && !message.memory_retracted && !message.memory_correction && !message.memory_excluded_from_context) {
      const interruption = document.createElement('div');
      interruption.className = 'answer-interruption';
      interruption.append('Réponse interrompue par la limite de génération.');
      if (message === messages.at(-1) && message.reply_kind === 'model') {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'continue-answer';
        button.textContent = 'Continuer';
        button.addEventListener('click', () => continueAnswer(message));
        interruption.append(button);
      }
      turn.append(interruption);
    }
    ui.messages.append(turn);
  }
  ui.thread.scrollTop = ui.thread.scrollHeight;
  updateControls();
}

function clearMemorySelection() {
  selectedMemory = null;
  ui['memory-confirm'].hidden = true;
  ui['memory-list'].inert = false;
  ui['show-withdrawn'].disabled = false;
  ui['retract-tests'].disabled = selectedTests.size === 0;
  ui['confirm-retract'].textContent = 'Retirer de la mémoire active';
}

function confirmMemorySelection(selection, target) {
  selectedMemory = selection;
  ui['memory-target'].textContent = target;
  ui['memory-confirm'].hidden = false;
  ui['memory-list'].inert = true;
  ui['show-withdrawn'].disabled = true;
  ui['retract-tests'].disabled = true;
  ui['cancel-retract'].focus();
}

async function refreshMemories() {
  selectedTests.clear();
  ui['retract-tests'].disabled = true;
  ui['memory-list'].replaceChildren();
  const withdrawn = ui['show-withdrawn'].checked;
  ui['show-withdrawn'].disabled = true;
  let memories;
  try {
    ({memories} = await request(withdrawn ? '/memories?retracted=true' : '/memories'));
  } finally {
    ui['show-withdrawn'].disabled = false;
  }
  if (!memories.length) {
    const empty = document.createElement('li');
    empty.textContent = 'Aucune préférence à afficher.';
    ui['memory-list'].append(empty);
  }
  for (const memory of memories) {
    const item = document.createElement('li');
    const label = document.createElement('strong');
    label.textContent = `${memory.topic} · ${memory.value}`;
    const statusLabels = {
      current: 'Actuelle',
      historical: 'Ancienne',
      conflicted: 'À clarifier',
      uncertain: 'Déclaration à clarifier',
      retracted: memory.retraction_reason === 'test' ? 'Retirée · Test' : 'Retirée',
    };
    const details = document.createElement('span');
    details.className = 'memory-period';
    details.textContent = statusLabels[memory.status] + ' · ' + (
      memory.period_text || (memory.status === 'current' ? 'Début non précisé' : 'Période non précisée')
    );
    if (memory.period_disputed) details.textContent += ' · Période à clarifier';
    const observation = document.createElement('time');
    observation.dateTime = memory.observed_at;
    observation.textContent = 'Déclarée le ' + memory.observed_at.slice(0, 10);
    observation.title = 'Déclaration : ' + memory.observed_at + '\nEnregistrement : ' + memory.recorded_at;
    details.append(document.createElement('br'), observation);
    item.append(label, details);
    appendSource(item, memory);
    ui['memory-list'].append(item);
    if (withdrawn) continue;

    const testLabel = document.createElement('label');
    const test = document.createElement('input');
    test.type = 'checkbox';
    test.setAttribute('aria-label', 'Sélectionner comme test ' + label.textContent);
    test.addEventListener('change', () => {
      if (test.checked) selectedTests.set(memory.id, label.textContent + ' · ' + observation.textContent);
      else selectedTests.delete(memory.id);
      ui['retract-tests'].disabled = selectedTests.size === 0;
    });
    testLabel.append(test, ' Test');
    item.prepend(testLabel);

    if (memory.status === 'current' || memory.status === 'conflicted') {
      const update = document.createElement('button');
      update.type = 'button';
      update.textContent = 'Mettre à jour';
      update.setAttribute('aria-label', 'Mettre à jour ' + label.textContent);
      update.addEventListener('click', () => {
        if (ui.message.value.trim()) {
          notice(ui['memory-status'], 'Le champ du chat contient un brouillon. Termine-le avant de préparer cette mise à jour.', true);
          return;
        }
        const subject = memory.topic.endsWith('préférée') ? 'ma' : 'mon';
        ui.message.value = memory.general ? 'Désormais, pour mes ' + memory.topic + ', je préfère '
          : 'Désormais, ' + subject + ' ' + memory.topic + ' est ';
        ui['memory-dialog'].close();
        ui.message.focus();
      });
      item.append(update);
    }

    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Retirer';
    button.setAttribute('aria-label', `Retirer ${memory.topic} · ${memory.value}`);
    button.addEventListener('click', () => {
      confirmMemorySelection({id: memory.id, button}, label.textContent + ' · ' + statusLabels[memory.status]);
    });
    item.append(button);
  }
}

ui['open-memory'].addEventListener('click', async () => {
  ui['show-withdrawn'].checked = false;
  clearMemorySelection();
  notice(ui['memory-status'], 'Chargement des préférences…');
  ui['memory-dialog'].showModal();
  try {
    await Promise.all([refreshMemories(), loadProposals()]);
    notice(ui['memory-status']);
  } catch (error) {
    notice(ui['memory-status'], error.status ? error.message : 'Impossible de charger la mémoire personnelle.', true);
  }
});
ui['show-withdrawn'].addEventListener('change', async () => {
  notice(ui['memory-status'], 'Chargement des préférences…');
  try {
    await refreshMemories();
    notice(ui['memory-status']);
  } catch (error) {
    notice(ui['memory-status'], error.status ? error.message : 'Impossible de charger la mémoire personnelle.', true);
  }
});
ui['retract-tests'].addEventListener('click', () => {
  if (selectedTests.size === 0) return;
  const selection = [...selectedTests.values()].join('\n');
  confirmMemorySelection(
    {ids: [...selectedTests.keys()], button: ui['retract-tests']},
    selection + '\nLes confirmations liées seront également retirées. Les messages restent dans les conversations.',
  );
  ui['confirm-retract'].textContent = 'Confirmer le retrait des tests';
});
ui['cancel-retract'].addEventListener('click', () => {
  const button = selectedMemory?.button;
  clearMemorySelection();
  button?.focus();
});

const proposalLabels = {
  proposed: 'En attente de validation', approved: 'Enregistré', rejected: 'Écarté', retracted: 'Retiré',
  historical: 'Historique', conflicted: 'En contradiction',
};

const proposalErrors = {
  invalid_interpretation: 'L’ancienne analyse n’a pas abouti.',
  input_too_long: 'Le texte dépasse le contexte disponible. Reformule-le dans un message plus court.',
  output_truncated: 'Ollama a atteint la limite de génération. Réessaie si une tentative est disponible.',
  output_incomplete: 'Ollama a renvoyé une réponse incomplète. Réessaie si une tentative est disponible.',
  output_too_large: 'La réponse d’Ollama est trop volumineuse.',
  json_invalid: 'Le JSON produit par Ollama est illisible.',
  schema_invalid: 'La réponse d’Ollama ne respecte pas le format demandé.',
  source_evidence_invalid: 'La citation ou la valeur ne correspond pas au message source.',
  date_invalid: 'La date proposée ne correspond pas à la déclaration ou au calendrier.',
  context_invalid: 'Le contexte ou le souvenir à corriger est ambigu.',
  source_changed: 'La source a changé ou a été retirée.',
  source_missing: 'La source n’est plus disponible.',
  extraction_failed: 'L’analyse locale a échoué.',
  ollama_timeout: 'Ollama a dépassé le délai de réponse. Vérifie qu’il est disponible.',
  ollama_unavailable: 'Ollama est indisponible ou a refusé la requête. Vérifie le terminal local.',
  ollama_format_unsupported: 'Ollama a refusé le format JSON contraint. Vérifie la version locale.',
  ollama_response_invalid: 'La réponse d’Ollama est illisible.',
  storage_error: 'SQLite n’a pas confirmé l’écriture. Réessaie depuis la file.',
  lease_expired: 'L’analyse précédente a été interrompue.',
  attempt_limit: 'Le nombre maximal de tentatives a été atteint.',
};

function proposalAction(text, action) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = text;
  button.addEventListener('click', action);
  return button;
}

function proposalCard(memory, enabled) {
  const card = document.createElement('li');
  const title = document.createElement('strong');
  title.textContent = memory.predicate + ' · ' + memory.object;
  const details = document.createElement('p');
  const temporalLabel = memory.valid_on
    ? (memory.date_precision === 'approximate' ? 'Date approximative ' : 'Date ') + memory.valid_on
    : 'Date inconnue';
  details.textContent = [
    proposalLabels[memory.status], temporalLabel,
    memory.date_text && memory.date_text !== memory.valid_on ? 'Expression source « ' + memory.date_text + ' »' : '',
    memory.operation === 'correct' ? 'Corrige le souvenir #' + memory.target_id :
      memory.operation === 'change' ? 'Succède au souvenir #' + memory.target_id :
      memory.operation === 'conflict' ? 'Contredit le souvenir #' + memory.target_id : '',
    memory.status === 'proposed' ? 'Confiance estimée par le modèle ' + Math.round(100 * memory.confidence) + ' %' : '',
  ].filter(Boolean).join(' · ');
  const quote = document.createElement('blockquote');
  quote.textContent = memory.quote;
  card.append(title, details, quote);
  appendSource(card, memory);
  if (memory.status === 'proposed') {
    card.append(
      proposalAction('Confirmer', () => decideProposal(memory, 'confirm')),
      proposalAction('Ne pas retenir', () => decideProposal(memory, 'reject')),
    );
  }
  if (enabled && ['proposed', 'approved', 'conflicted'].includes(memory.status)) {
    card.append(proposalAction('Corriger', () => prepareCorrection(memory)));
  }
  if (['approved', 'conflicted', 'historical'].includes(memory.status)) {
    card.append(proposalAction('Retirer de la mémoire', () => decideProposal(memory, 'retract')));
  }
  return card;
}

async function loadProposals(before = null) {
  const suffix = before === null ? '' : '?before=' + before;
  const {enabled, memories, jobs} = await request('/memory-proposals' + suffix);
  ui['proposal-panel'].hidden = !enabled && !memories.length && before === null;
  if (before === null) ui['proposal-list'].replaceChildren();
  for (const memory of memories) ui['proposal-list'].append(proposalCard(memory, enabled));
  proposalBefore = memories.at(-1)?.id ?? null;
  ui['more-proposals'].hidden = memories.length < 30;
  const queued = jobs.filter((job) => job.status === 'pending');
  const running = jobs.filter((job) => job.status === 'running');
  const failed = jobs.filter((job) => job.status === 'failed');
  const counts = [...queued.map((job) => job.count + ' en attente avec ' + job.extractor_model),
    ...running.map((job) => job.count + ' en cours avec ' + job.extractor_model)];
  ui['proposal-queue'].textContent = counts.join(' · ') || 'Aucun message en attente d’analyse.';
  const failures = ui['proposal-failures'];
  failures.hidden = !failed.length;
  failures.replaceChildren();
  for (const job of failed) {
    const row = document.createElement('li');
    const explanation = proposalErrors[job.last_error] ?? 'L’analyse a échoué.';
    row.textContent = job.count + ' en échec avec ' + job.extractor_model + ' · ' + explanation + ' ';
    if (job.retry_job_id !== null) {
      const retry = proposalAction('Réessayer l’analyse', () => processProposal(job.retry_job_id));
      retry.disabled = job.extractor_model !== ui.model.value;
      row.append(retry);
    }
    failures.append(row);
  }
  ui['process-proposal'].hidden = !enabled;
  ui['process-proposal'].disabled = !queued.some((job) => job.extractor_model === ui.model.value);
}

async function proposalWork(action) {
  if (workingOnProposals) return;
  workingOnProposals = true;
  ui['proposal-panel'].inert = true;
  try {
    await action();
  } catch (error) {
    notice(ui['proposal-status'], error.status ? error.message : 'La requête mémoire a échoué.', true);
  } finally {
    workingOnProposals = false;
    ui['proposal-panel'].inert = false;
  }
}

async function decideProposal(memory, decision) {
  await proposalWork(async () => {
    const result = await post('/memory-proposals/' + memory.id + '/review', {revision: memory.revision, decision});
    notice(ui['proposal-status'], 'Décision enregistrée dans SQLite · ' + proposalLabels[result.status]);
    await loadProposals();
    if (active !== null) await openConversation(active);
  });
}

function prepareCorrection(memory) {
  if (ui.message.value.trim()) {
    notice(ui['proposal-status'], 'Termine le brouillon du chat avant de préparer la correction.', true);
    return;
  }
  ui['memory-dialog'].close();
  const pending = memory.status === 'proposed';
  if (!pending) ui.message.value = 'Correction du souvenir #' + memory.id + ' – ';
  notice(ui['chat-status'], pending
    ? 'Reformule le fait dans le chat, puis écarte la proposition initiale depuis la revue.'
    : 'Complète ce message avec la valeur ou la date corrigée, puis analyse-le dans la revue.');
  updateControls();
  ui.message.focus();
}

async function processProposal(retryJobId = null) {
  await proposalWork(async () => {
    notice(ui['proposal-status'], 'Analyse locale en cours…');
    const {result} = await post('/memory-proposals/process', {model: ui.model.value, retry_job_id: retryJobId});
    const message = !result
      ? (retryJobId === null ? 'Aucun message prêt pour ce modèle.' : 'Réessai indisponible. Vérifie la file et le modèle.')
      : result.status === 'lost' ? 'Cette tentative a perdu sa réservation.'
      : result.diagnostic
        ? (proposalErrors[result.diagnostic] ?? 'L’analyse a échoué.') + ' Aucune proposition créée.'
        : result.candidate_count === 0 ? 'Analyse terminée. Aucune nouvelle proposition.'
        : result.candidate_count + ' proposition(s) en attente de validation.';
    notice(ui['proposal-status'], message, Boolean(result?.diagnostic));
    await loadProposals();
    if (active !== null) await openConversation(active);
  });
}

ui['process-proposal'].addEventListener('click', () => processProposal());

ui['more-proposals'].addEventListener('click', () => proposalWork(() => loadProposals(proposalBefore)));

ui['memory-dialog'].addEventListener('cancel', (event) => {
  if (workingOnProposals || retracting || !ui['memory-confirm'].hidden) {
    event.preventDefault();
    if (!retracting) ui['cancel-retract'].click();
  }
});
ui['confirm-retract'].addEventListener('click', async () => {
  if (!selectedMemory || retracting) return;
  retracting = true;
  const {id, ids} = selectedMemory;
  const close = ui['memory-dialog'].querySelector('header button');
  const controls = [close, ui['cancel-retract'], ui['confirm-retract']];
  for (const button of controls) button.disabled = true;
  notice(ui['memory-status'], 'Retrait en cours…');
  try {
    if (ids) await post('/memories/retract-tests', {candidate_ids: ids, confirmed: true});
    else await post(`/memories/${id}/retract`, {});
    notice(ui['memory-status'], ids ? 'Tests retirés de la mémoire active.' : 'Souvenir retiré de la mémoire active.');
    clearMemorySelection();
    try {
      await refreshMemories();
      if (active !== null) await openConversation(active);
    } catch {
      notice(ui['memory-status'], 'Souvenir retiré. Actualise la page pour recharger les données.');
    }
  } catch (error) {
    notice(ui['memory-status'], error.status ? error.message : 'Impossible de confirmer le retrait.', true);
    if (error.status === 409) {
      clearMemorySelection();
      await refreshMemories().catch(() => {});
    }
  } finally {
    retracting = false;
    for (const button of controls) button.disabled = false;
    if (ui['memory-confirm'].hidden) close.focus();
  }
});

async function refreshHistory() {
  ({conversations} = await request('/conversations'));
  renderHistory();
}

function selectConversation(id, messages, sourceId, scope) {
  active = id;
  const url = new URL(window.location);
  if (id === null) url.searchParams.delete('conversation');
  else url.searchParams.set('conversation', id);
  if (sourceId) url.searchParams.set('message', sourceId);
  else url.searchParams.delete('message');
  window.history.replaceState(null, '', url);
  renderHistory();
  renderMessages(messages, scope);
  if (sourceId) {
    const source = document.getElementById(`message-${sourceId}`);
    source?.scrollIntoView({block: 'center'});
    source?.focus({preventScroll: true});
  }
}

async function openConversation(id, sourceId) {
  const {messages, memory_scope} = await request(`/conversations/${id}`);
  selectConversation(id, messages, sourceId, memory_scope);
}

async function newConversation() {
  const {id} = await post('/conversations', {});
  selectConversation(id, []);
}

ui['delete-confirm'].addEventListener('submit', async (event) => {
  if (event.submitter !== ui['confirm-delete']) return;
  event.preventDefault();
  const id = selectedConversationToDelete;
  selectedConversationToDelete = null;
  ui['delete-dialog'].close();
  await run(async () => {
    await request(`/conversations/${id}`, {
      method: 'DELETE', headers: {'X-Double-Numerique': 'chat'},
    });
    conversations = conversations.filter((item) => item.id !== id);
    if (active === id) {
      ui.message.value = '';
      selectConversation(null, []);
    } else {
      renderHistory();
    }

    const next = active ?? conversations[0]?.id;
    try {
      if (next !== undefined) await openConversation(next);
      notice(ui['chat-status'], 'Conversation supprimée.');
    } catch {
      notice(ui['chat-status'], 'Conversation supprimée. Actualisez la page pour recharger les messages.', true);
    }
  }, 'Impossible de confirmer la suppression de la conversation.');
  (ui.history.querySelector('[aria-current]') ?? ui['new-chat']).focus();
});

async function refreshModels() {
  loadingModels = true;
  const previous = ui.model.value;
  notice(ui['model-status'], 'Vérification des modèles locaux…');
  updateControls();
  try {
    const {choices} = await request('/models');
    const models = choices.filter((choice) => choice.available).map((choice) => choice.name);
    ui.model.replaceChildren(...choices.map(({name, available}) => {
      const option = new Option(available ? name : `${name} (indisponible)`, name);
      option.disabled = !available;
      return option;
    }));
    if (!models.length) {
      ui.model.add(new Option('Aucun modèle disponible', '', true, true), 0);
      notice(ui['model-status'], 'Les modèles choisis pour le chat sont indisponibles dans Ollama.', true);
    } else {
      ui.model.value = models.includes(previous) ? previous : models[0];
      notice(ui['model-status']);
    }
  } catch (error) {
    ui.model.replaceChildren(new Option('Ollama indisponible', ''));
    notice(ui['model-status'], error.status ? error.message : 'Vérifiez qu’Ollama a démarré, puis actualisez.', true);
  } finally {
    loadingModels = false;
    updateControls();
  }
}

async function run(action, fallback) {
  if (busy) return;
  busy = true;
  notice(ui['chat-status']);
  updateControls();
  try {
    await action();
  } catch (error) {
    notice(ui['chat-status'], error.status ? error.message : fallback, true);
  } finally {
    busy = false;
    updateControls();
  }
}

function continueAnswer(message) {
  run(async () => {
    notice(ui['chat-status'], 'Ollama poursuit la réponse…');
    let result;
    try {
      result = await post(`/conversations/${active}/messages/${message.id}/continue`, {
        model: ui.model.value,
        offset: Array.from(message.content).length,
      });
    } catch (error) {
      if (error.status === 409) await Promise.allSettled([openConversation(active)]);
      throw error;
    }
    renderMessages(result.messages, result.memory_scope);
    notice(ui['chat-status'], 'Suite enregistrée.');
  }, 'Impossible de continuer la réponse.');
}

ui['new-chat'].addEventListener('click', () => run(async () => {
  await newConversation();
  ui.message.value = '';
  await refreshHistory();
}, 'Impossible de créer la conversation.'));
ui['refresh-models'].addEventListener('click', refreshModels);
ui['reset-memory-scope'].addEventListener('click', () => run(async () => {
  const result = await post(`/conversations/${active}/memory-scope/reset`, {});
  renderMessages(result.messages, result.memory_scope);
  notice(ui['chat-status'], 'La capture des préférences est de nouveau disponible.');
  ui.message.focus();
}, 'Impossible de quitter le mode actif.'));
ui.message.addEventListener('input', updateControls);
ui.message.addEventListener('compositionstart', () => { composingMessage = true; });
ui.message.addEventListener('compositionend', () => { composingMessage = false; });
ui.message.addEventListener('keydown', (event) => {
  if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
  // Certaines séquences IME signalent encore la validation par le code 229.
  if (event.defaultPrevented || composingMessage || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!event.repeat && !ui.send.disabled) ui.compose.requestSubmit(ui.send);
});
ui.compose.addEventListener('submit', (event) => {
  event.preventDefault();
  const content = ui.message.value.trim();
  if (ui.send.disabled || composingMessage || !content) return;
  const model = ui.model.value;
  run(async () => {
    if (active === null) await newConversation();
    notice(ui['chat-status'], 'Ollama prépare une réponse…');
    let result;
    try {
      result = await post(`/conversations/${active}/messages`, {content, model});
    } catch (error) {
      if (error.status === 502) ui.message.value = '';
      await Promise.allSettled([openConversation(active), refreshHistory()]);
      throw error;
    }
    ui.message.value = '';
    renderMessages(result.messages, result.memory_scope);
    notice(ui['chat-status'], 'Réponse enregistrée.');
    await refreshHistory();
  }, 'Vérifiez l’historique avant de renvoyer votre message.');
});

renderMessages([]);
async function loadModels() {
  // L’interface peut être prête quelques instants avant le serveur Ollama.
  await refreshModels();
  if (!ui.model.value && ui.model.options[0]?.text === 'Ollama indisponible') {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    if (!loadingModels) await refreshModels();
  }
}
loadModels();
run(async () => {
  await refreshHistory();
  const params = new URL(window.location).searchParams;
  const selected = params.get('conversation');
  const conversation = conversations.find((item) => String(item.id) === selected) || conversations[0];
  if (conversation) await openConversation(conversation.id, String(conversation.id) === selected ? params.get('message') : null);
}, 'Impossible de charger l’historique.');
