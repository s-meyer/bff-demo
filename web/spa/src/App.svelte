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
      error = 'Please enter a title';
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
  <h1>BFF Demo</h1>

  {#if loading}
    <p>Loading…</p>
  {:else if !user}
    <p>You are not signed in.</p>
    <button onclick={login}>Sign in</button>
  {:else}
    <p class="row">
      Signed in as <strong>{user.name}</strong> ({user.email})
      <button class="secondary" onclick={() => run(logout)}>Sign out</button>
    </p>

    <section>
      <h2>Todos (via BFF → internal API)</h2>
      <form onsubmit={addTodo} class="row">
        <input bind:value={newTitle} placeholder="New todo" maxlength="200" />
        <button type="submit">Add</button>
      </form>
      <ul>
        {#each todos as todo (todo.id)}
          <li>{todo.title}</li>
        {:else}
          <li class="muted">No todos yet</li>
        {/each}
      </ul>
    </section>

    <section>
      <h2>Who sees what?</h2>
      <p>
        <code>document.cookie</code> in the browser:
        <code>{JSON.stringify(document.cookie)}</code>
        <span class="muted">(empty, because the session cookie is HttpOnly)</span>
      </p>
      <button class="secondary" onclick={showClaims}>Show the claims the API sees in the token</button>
      {#if apiClaims}
        <pre>{JSON.stringify(apiClaims, null, 2)}</pre>
      {/if}
    </section>
  {/if}

  {#if error}
    <p class="error">{error}</p>
  {/if}
</main>
