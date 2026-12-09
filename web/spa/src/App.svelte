<script>
  import { onMount } from 'svelte';
  import { api, fetchMe, login, logout } from './bff.js';

  let loading = $state(true);
  let user = $state(null);
  let todos = $state([]);
  let newTitle = $state('');
  let apiClaims = $state(null);
  let error = $state('');

  async function run(action) {
    error = '';
    try {
      await action();
    } catch (e) {
      if (e.status === 401) user = null;
      error = e.message;
    }
  }

  onMount(async () => {
    await run(async () => {
      user = await fetchMe();
      if (user) todos = await api('/todos');
    });
    loading = false;
  });

  async function addTodo(event) {
    event.preventDefault();
    const title = newTitle.trim();
    if (!title) {
      error = 'Bitte einen Titel eingeben';
      return;
    }
    await run(async () => {
      const item = await api('/todos', { method: 'POST', body: JSON.stringify({ title }) });
      todos = [...todos, item];
      newTitle = '';
    });
  }

  async function showClaims() {
    await run(async () => {
      apiClaims = await api('/me');
    });
  }
</script>

<main>
  <h1>BFF-Demo</h1>

  {#if loading}
    <p>Lade …</p>
  {:else if !user}
    <p>Du bist nicht angemeldet.</p>
    <button onclick={login}>Anmelden</button>
  {:else}
    <p class="row">
      Angemeldet als <strong>{user.name}</strong> ({user.email})
      <button class="secondary" onclick={() => run(logout)}>Abmelden</button>
    </p>

    <section>
      <h2>Todos (über BFF → interne API)</h2>
      <form onsubmit={addTodo} class="row">
        <input bind:value={newTitle} placeholder="Neues Todo" maxlength="200" />
        <button type="submit">Hinzufügen</button>
      </form>
      <ul>
        {#each todos as todo (todo.id)}
          <li>{todo.title}</li>
        {:else}
          <li class="muted">Noch keine Todos</li>
        {/each}
      </ul>
    </section>

    <section>
      <h2>Was sieht wer?</h2>
      <p>
        <code>document.cookie</code> im Browser:
        <code>{JSON.stringify(document.cookie)}</code>
        <span class="muted">(leer, weil das Session-Cookie HttpOnly ist)</span>
      </p>
      <button class="secondary" onclick={showClaims}>Claims anzeigen, die die API im Token sieht</button>
      {#if apiClaims}
        <pre>{JSON.stringify(apiClaims, null, 2)}</pre>
      {/if}
    </section>
  {/if}

  {#if error}
    <p class="error">{error}</p>
  {/if}
</main>
