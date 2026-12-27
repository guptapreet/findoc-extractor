// Uploading, samples and deleting. The review form itself is plain HTML and works without this file.
const message = document.getElementById("message");
const upload = document.getElementById("upload");

function say(text, failed = false) {
  message.textContent = text;
  message.classList.toggle("failed", failed);
}

function setBusy(busy) {
  for (const button of document.querySelectorAll("button")) button.disabled = busy;
}

async function send(file) {
  if (file.size > Number(upload.dataset.maxBytes)) return say("This file is too large.", true);
  setBusy(true);
  say("Reading the document. This usually takes 5 to 20 seconds…");
  try {
    const body = new FormData();
    body.append("file", file, file.name);
    const response = await fetch("/documents", { method: "POST", body });
    const answer = await response.json();
    if (response.ok) return location.assign(`/review/${answer.id}`); // stay busy until the next page opens
    say(answer.detail, true);
  } catch {
    say("Could not reach the server. Please check your connection and try again.", true);
  }
  setBusy(false);
}

upload?.addEventListener("submit", (event) => {
  event.preventDefault();
  send(upload.elements.file.files[0]);
});

// A sample takes the same road as any other upload: fetch the file, then send it.
for (const button of document.querySelectorAll("[data-sample]")) {
  button.addEventListener("click", async () => {
    const name = button.dataset.sample;
    try {
      const response = await fetch(`/static/samples/${name}`);
      if (!response.ok) throw new Error("no sample");
      send(new File([await response.blob()], name));
    } catch {
      say("Could not load the sample.", true);
    }
  });
}

document.querySelector("[data-delete]")?.addEventListener("click", async (event) => {
  if (!confirm("Delete this document, its values and its audit trail? This can't be undone.")) return;
  try {
    const response = await fetch(`/documents/${event.target.dataset.delete}`, { method: "DELETE" });
    if (response.ok || response.status === 404) return location.assign("/");
    say("Could not delete the document. Please try again.", true);
  } catch {
    say("Could not reach the server. Please try again.", true);
  }
});

// The browser may show a page from memory after "Back", with its buttons still disabled.
addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
