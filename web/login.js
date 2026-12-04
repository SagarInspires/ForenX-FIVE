"use strict";

const form = document.getElementById("loginForm");
const feedback = document.getElementById("loginFeedback");
const submit = document.getElementById("loginSubmit");
const mode = document.getElementById("loginMode");
let signup = false;

mode.addEventListener("click", () => {
  signup = !signup;
  document.getElementById("loginHeading").textContent = signup ? "Create an account" : "Sign in";
  document.getElementById("inviteField").hidden = !signup;
  form.elements.invite.required = signup;
  form.elements.password.autocomplete = signup ? "new-password" : "current-password";
  submit.textContent = signup ? "Create account" : "Sign in";
  mode.textContent = signup ? "Back to sign in" : "Create an account";
  feedback.textContent = "";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  submit.disabled = mode.disabled = true;
  feedback.textContent = signup ? "Creating account…" : "Signing in…";
  try {
    const {email, password, invite} = Object.fromEntries(new FormData(form));
    const response = await fetch(signup ? "/api/auth/signup" : "/api/auth/login", {
      method: "POST",
      headers: {"X-Workbench": "1", "Content-Type": "application/json"},
      body: JSON.stringify(signup ? {email, password, invite} : {email, password})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    location.replace("/");
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    submit.disabled = mode.disabled = false;
  }
});
