<script setup>
import { computed, ref } from "vue";
import axios from "axios";

const err = ref("");

// Auth
const username = ref("");
const password = ref("");
const accessToken = ref("");

// Health
const health = ref(null);

// Board/card selection
const boards = ref([]);
const boardsLoading = ref(false);
const selectedBoardId = ref("");

const snapshot = ref(null);
const snapshotLoading = ref(false);
const selectedCardId = ref("");

// Direct upload form
const ownerType = ref("card"); // card|chat
const file = ref(null);
const attachmentId = ref(null);
const uploadUrl = ref("");
const uploadProgress = ref(0);
const completedAttachment = ref(null);

const cardOptions = computed(() => {
  if (!snapshot.value) return [];
  const cols = new Map((snapshot.value.columns || []).map((c) => [c.id, c.name]));
  return (snapshot.value.cards || []).map((c) => ({
    id: String(c.id),
    label: `[${cols.get(c.column) || "?"}] ${c.title}`,
  }));
});

const canInit = computed(() => {
  if (!accessToken.value || !file.value) return false;
  if (ownerType.value === "card") return !!selectedBoardId.value && !!selectedCardId.value;
  if (ownerType.value === "chat") return !!selectedBoardId.value; // message id can be 0 for chat
  return false;
});

function setAuthHeader() {
  axios.defaults.headers.common.Authorization = `Bearer ${accessToken.value}`;
}

async function login() {
  err.value = "";
  try {
    const r = await axios.post("/api/auth/token/", { username: username.value, password: password.value });
    accessToken.value = r.data.access;
    setAuthHeader();
    await loadBoards();
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  }
}

async function checkHealth() {
  err.value = "";
  try {
    const r = await axios.get("/api/health/");
    health.value = r.data;
  } catch (e) {
    err.value = String(e);
  }
}

async function loadBoards() {
  err.value = "";
  boardsLoading.value = true;
  try {
    const r = await axios.get("/api/boards/");
    // DRF PageNumberPagination -> {count,next,previous,results}
    boards.value = r.data.results || r.data || [];
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  } finally {
    boardsLoading.value = false;
  }
}

async function loadSnapshot() {
  err.value = "";
  snapshot.value = null;
  selectedCardId.value = "";
  if (!selectedBoardId.value) return;
  snapshotLoading.value = true;
  try {
    const r = await axios.get(`/api/boards/${selectedBoardId.value}/snapshot/`);
    snapshot.value = r.data;
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  } finally {
    snapshotLoading.value = false;
  }
}

async function initDirectUpload() {
  err.value = "";
  completedAttachment.value = null;
  uploadProgress.value = 0;
  attachmentId.value = null;
  uploadUrl.value = "";
  try {
    const f = file.value;
    const payload = {
      owner_type: ownerType.value,
      owner_id: ownerType.value === "card" ? Number(selectedCardId.value) : 0,
      filename: f.name,
      mime: f.type || "application/octet-stream",
      total_size: f.size,
    };
    if (ownerType.value === "chat") payload.board_id = Number(selectedBoardId.value);

    const r = await axios.post("/api/uploads/presign/init/", payload);
    attachmentId.value = r.data.attachment_id;
    uploadUrl.value = r.data.upload_url;
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  }
}

async function putToMinio() {
  err.value = "";
  uploadProgress.value = 0;
  try {
    const f = file.value;
    if (!uploadUrl.value) throw new Error("missing upload_url");

    // Use axios to get progress events (requires MinIO bucket CORS allowing PUT from this origin).
    await axios.put(uploadUrl.value, f, {
      headers: { "Content-Type": f.type || "application/octet-stream" },
      onUploadProgress: (evt) => {
        if (!evt.total) return;
        uploadProgress.value = Math.round((evt.loaded / evt.total) * 100);
      },
      // Presigned URL is absolute; do not attach API base or auth header.
      transformRequest: (x) => x,
    });
    uploadProgress.value = 100;
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  }
}

async function completeDirectUpload() {
  err.value = "";
  try {
    if (!attachmentId.value) throw new Error("missing attachment_id");
    const r = await axios.post(`/api/uploads/presign/${attachmentId.value}/complete/`, {});
    completedAttachment.value = r.data;
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  }
}

async function abortDirectUpload() {
  err.value = "";
  try {
    if (!attachmentId.value) throw new Error("missing attachment_id");
    await axios.delete(`/api/uploads/presign/${attachmentId.value}/`);
    attachmentId.value = null;
    uploadUrl.value = "";
    uploadProgress.value = 0;
  } catch (e) {
    err.value = e?.response?.data ? JSON.stringify(e.response.data, null, 2) : String(e);
  }
}

function onFileChange(e) {
  file.value = e.target.files?.[0] || null;
}
</script>

<template>
  <main style="font-family: system-ui; padding: 24px; max-width: 900px">
    <h1>Cowork</h1>

    <section style="margin: 16px 0; padding: 12px; border: 1px solid #e5e7eb; border-radius: 8px">
      <h2 style="margin: 0 0 8px">Login (JWT)</h2>
      <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
        <input v-model="username" placeholder="username" />
        <input v-model="password" placeholder="password" type="password" />
        <button @click="login">Login</button>
        <button @click="checkHealth">Check /api/health/</button>
        <button :disabled="!accessToken || boardsLoading" @click="loadBoards">Reload boards</button>
      </div>
      <div v-if="accessToken" style="margin-top: 8px; font-size: 12px; color: #334155">
        access token loaded (not shown)
      </div>
      <pre v-if="health">{{ health }}</pre>
    </section>

    <section style="margin: 16px 0; padding: 12px; border: 1px solid #e5e7eb; border-radius: 8px">
      <h2 style="margin: 0 0 8px">MinIO Direct Upload Demo (presign PUT)</h2>

      <div style="display: grid; grid-template-columns: 180px 1fr; gap: 8px; align-items: center; margin-bottom: 8px">
        <label>board</label>
        <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
          <select v-model="selectedBoardId" @change="loadSnapshot" :disabled="boardsLoading || !accessToken">
            <option value="" disabled>Select a board...</option>
            <option v-for="b in boards" :key="b.id" :value="String(b.id)">{{ b.name }} (#{{ b.id }})</option>
          </select>
          <button :disabled="!selectedBoardId || snapshotLoading" @click="loadSnapshot">Load cards</button>
          <span v-if="snapshotLoading" style="font-size: 12px; color: #64748b">loading...</span>
        </div>
      </div>

      <div style="display: grid; grid-template-columns: 180px 1fr; gap: 8px; align-items: center">
        <label>owner_type</label>
        <select v-model="ownerType">
          <option value="card">card</option>
          <option value="chat">chat</option>
        </select>

        <label v-if="ownerType === 'card'">card</label>
        <select v-if="ownerType === 'card'" v-model="selectedCardId" :disabled="!snapshot || snapshotLoading">
          <option value="" disabled>Select a card...</option>
          <option v-for="c in cardOptions" :key="c.id" :value="c.id">{{ c.label }}</option>
        </select>

        <label v-if="ownerType === 'chat'">chat owner_id</label>
        <div v-if="ownerType === 'chat'" style="font-size: 12px; color: #64748b">
          chat uploads use owner_id=0 (message id optional; this demo uses 0)
        </div>

        <label>file</label>
        <input type="file" @change="onFileChange" />
      </div>

      <div style="display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px">
        <button :disabled="!canInit" @click="initDirectUpload">1) Init</button>
        <button :disabled="!uploadUrl" @click="putToMinio">2) PUT to MinIO (with progress)</button>
        <button :disabled="!attachmentId" @click="completeDirectUpload">3) Complete</button>
        <button :disabled="!attachmentId" @click="abortDirectUpload">Abort</button>
      </div>

      <div style="margin-top: 10px; font-size: 13px">
        <div>attachment_id: {{ attachmentId }}</div>
        <div>upload progress: {{ uploadProgress }}%</div>
      </div>

      <pre v-if="uploadUrl" style="white-space: pre-wrap; font-size: 12px">upload_url: {{ uploadUrl }}</pre>
      <pre v-if="completedAttachment" style="white-space: pre-wrap">{{ completedAttachment }}</pre>

      <details style="margin-top: 12px">
        <summary style="cursor: pointer">CORS / 403 Troubleshooting</summary>
        <div style="margin-top: 8px; font-size: 13px; color: #334155; line-height: 1.5">
          <p><b>Browser CORS error</b> (usually shows in DevTools Console, request may not reach MinIO):</p>
          <ul>
            <li>Check bucket CORS: <code>minio/cors.json</code> must include your frontend origin (scheme+host+port), and allow <code>PUT</code>.</li>
            <li>Restart MinIO init: <code>docker compose --profile minio up --build</code> to re-apply CORS.</li>
          </ul>
          <p><b>HTTP 403 from MinIO on PUT</b> (request reached MinIO but was rejected):</p>
          <ul>
            <li>Signature mismatch: ensure you PUT to <b>exactly</b> the returned <code>upload_url</code> (don’t change host/port/path).</li>
            <li>Endpoint mismatch: backend signs using <code>S3_PUBLIC_ENDPOINT_URL</code>; it must match the URL that the browser actually uses (independent domain/port is OK).</li>
            <li>Expired URL: init returns a 1-hour presigned URL; re-init if you waited too long.</li>
            <li>Headers mismatch: this demo sets <code>Content-Type</code>; keep it consistent with what backend used to presign.</li>
          </ul>
        </div>
      </details>
    </section>

    <pre v-if="err" style="color: #b91c1c; white-space: pre-wrap">{{ err }}</pre>
  </main>
</template>
