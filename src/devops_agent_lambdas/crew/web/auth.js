// Cognito sign-in: the browser talks to Cognito directly; tokens live in sessionStorage, so in one tab.

/** Filled once from /api/config: region, clientId, project, dev. */
export const config = {};

export const session = {
  get access() { return sessionStorage.getItem("crew.access"); },
  get refresh() { return sessionStorage.getItem("crew.refresh"); },
  get email() { return sessionStorage.getItem("crew.email") || ""; },
  // The server's own name for this person: what was typed at sign-in can have other capitals.
  set email(who) { if (who) sessionStorage.setItem("crew.email", who); },
  save(result, email) {
    sessionStorage.setItem("crew.access", result.AccessToken);
    if (result.RefreshToken) sessionStorage.setItem("crew.refresh", result.RefreshToken);
    if (email) sessionStorage.setItem("crew.email", email);
  },
  clear() { ["crew.access", "crew.refresh", "crew.email"].forEach((k) => sessionStorage.removeItem(k)); },
};

// A link in a message opens a new tab. It gets the sign-in from a tab that is open already, and
// signing out in one of them signs out all that share it. Only pages of this address can listen.
let tabs = null;
let borrowed = null; // set while this tab waits for an answer

export function joinTabs(onSignedOut) {
  if (!("BroadcastChannel" in globalThis)) return;
  tabs = new BroadcastChannel("crew.session");
  tabs.onmessage = ({ data }) => {
    if (data.what === "ask" && session.access) tabs.postMessage({ what: "session", access: session.access, refresh: session.refresh, email: session.email });
    if (data.what === "session" && borrowed) {
      session.save({ AccessToken: data.access, RefreshToken: data.refresh }, data.email);
      borrowed();
    }
    if (data.what === "out" && session.access && session.refresh === data.refresh) onSignedOut();
  };
}

// Waits a moment for a tab that is signed in. Afterwards session.access says whether there was one.
export async function borrowSession(wait = 200) {
  if (!tabs || session.access) return;
  await new Promise((done) => {
    borrowed = done;
    tabs.postMessage({ what: "ask" });
    setTimeout(done, wait);
  });
  borrowed = null;
}

export const tellSignedOut = (refresh) => tabs?.postMessage({ what: "out", refresh });

export async function cognito(action, body) {
  let res;
  try {
    res = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
      method: "POST",
      headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}` },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("We couldn't reach the sign-in service. Check your connection and try again.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const type = String(data.__type || "").split("#").pop();
    const known = {
      NotAuthorizedException: notAuthorized(data.message),
      PasswordResetRequiredException: "Your password was reset. Press Forgot your password? to choose a new one.",
      CodeMismatchException: "That code didn't match. Use the newest code from your app.",
      EnableSoftwareTokenMFAException: "That code didn't match. Use the newest code from your app.",
      InvalidPasswordException: passwordRule(data.message),
      ExpiredCodeException: "That code has expired. Use the newest one.",
      TooManyRequestsException: "Too many tries. Wait a minute and try again.",
      // Password resets are counted by the hour.
      LimitExceededException: "Too many tries. Wait an hour, then try once.",
      TooManyFailedAttemptsException: "Too many tries. Wait an hour, then try once.",
      CodeDeliveryFailureException: "We couldn't send the email just now. Please try again in a few minutes.",
      InvalidParameterException: /verified email/i.test(data.message || "")
        ? "This account can't reset its own password yet. Ask your admin to reset it for you." : null,
    };
    const theirs = type === "InternalErrorException" || res.status >= 500;
    const error = new Error(known[type] || (theirs ? "The sign-in service has a problem just now. Try again in a few minutes."
      : "That didn't work. Check what you typed and try again."));
    error.type = type;
    throw error;
  }
  return data;
}

// Cognito answers NotAuthorizedException for several different problems.
function notAuthorized(message = "") {
  if (/temporary password has expired/i.test(message)) return "Your invitation has expired. Ask your admin to send a new one.";
  if (/attempts exceeded/i.test(message)) return "Too many tries. Wait a few minutes and try again.";
  if (/disabled/i.test(message)) return "This account is turned off. Ask your admin.";
  if (/session/i.test(message)) return "Your sign-in timed out. Please enter your email and password again.";
  if (/cannot be reset in the current state/i.test(message)) return "You haven't chosen your own password yet. Sign in with the temporary password from your invitation email.";
  return "That email or password isn't right.";
}

// Cognito says "Password does not conform to policy: Password must have uppercase characters".
function passwordRule(message = "") {
  const rule = message.split(":").pop().trim();
  return rule ? `${rule.replace(/\.$/, "")}.` : "That password is too weak.";
}

// A forgotten password: Cognito emails a code, then the code and a new password replace
// the old one. The person signs in as usual afterwards, with their second step.
export const sendResetCode = (email) => cognito("ForgotPassword", { ClientId: config.clientId, Username: email });

export const resetPassword = (email, code, password) => cognito("ConfirmForgotPassword", {
  ClientId: config.clientId, Username: email, ConfirmationCode: code, Password: password,
});

// What Cognito answers when the person really has to sign in again.
const SIGNED_OUT = ["NotAuthorizedException", "UserNotFoundException", "PasswordResetRequiredException"];

// False: sign in again. Anything else that goes wrong is worth another try, so the session stays.
export async function refreshTokens() {
  const mine = session.refresh;
  if (!mine) return false;
  try {
    const data = await cognito("InitiateAuth", {
      AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: config.clientId, AuthParameters: { REFRESH_TOKEN: mine },
    });
    if (session.refresh !== mine) return false; // signed out meanwhile
    session.save(data.AuthenticationResult);
    return true;
  } catch (e) {
    if (SIGNED_OUT.includes(e.type)) return false;
    throw new ApiError("We couldn't check your sign-in just now. Try again in a moment.");
  }
}

// `signedOut`: the tokens could not be refreshed. `slow`: still running, not a failure.
// `status`: the server refused, and the message is its own words. `code`: what it needs, for the page to ask. `usd` and `ref`: what else it added.
export class ApiError extends Error {
  constructor(message, { slow = false, signedOut = false, status = 0, code = "", usd = 0, ref = "" } = {}) {
    super(message);
    Object.assign(this, { slow, signedOut, status, code, usd, ref });
  }
}

// Calls the Crew Room API. A 401 refreshes the tokens and tries once more. A Blob (part of a file) goes as it is.
// `as`: how to read a good answer, for example "arrayBuffer" for sound.
export async function callApi(method, path, body, { as = "json", ...more } = {}) {
  const raw = body instanceof Blob;
  for (let attempt = 0; ; attempt++) {
    let res;
    try {
      res = await fetch(path, {
        method,
        headers: { Authorization: `Bearer ${session.access}`, ...(body ? { "Content-Type": raw ? "application/octet-stream" : "application/json" } : {}) },
        body: body && !raw ? JSON.stringify(body) : body,
        ...more,
      });
    } catch {
      throw new ApiError("We couldn't reach your Crew Room. Check your connection and try again.");
    }
    if (res.status === 401 && attempt === 0 && (await refreshTokens())) continue;
    if (res.status === 401) throw new ApiError("Your session ended. Sign in again.", { signedOut: true });
    // The CloudFront address stops waiting after a minute; the work goes on in AWS.
    if (res.status === 504) throw new ApiError("This is taking longer than usual. It keeps going, and the room updates when it's done.", { slow: true });
    if (res.ok && as !== "json") return res[as]();
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.error || `Request failed (${res.status})`, { status: res.status, code: data.code, usd: data.usd, ref: data.ref });
    return data;
  }
}
