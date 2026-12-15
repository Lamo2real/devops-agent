// Cognito sign-in: the browser talks to Cognito directly; tokens live in sessionStorage.

/** Filled once from /api/config: region, clientId, project, dev. */
export const config = {};

export const session = {
  get access() { return sessionStorage.getItem("crew.access"); },
  get refresh() { return sessionStorage.getItem("crew.refresh"); },
  get email() { return sessionStorage.getItem("crew.email") || ""; },
  save(result, email) {
    sessionStorage.setItem("crew.access", result.AccessToken);
    if (result.RefreshToken) sessionStorage.setItem("crew.refresh", result.RefreshToken);
    if (email) sessionStorage.setItem("crew.email", email);
  },
  clear() { ["crew.access", "crew.refresh", "crew.email"].forEach((k) => sessionStorage.removeItem(k)); },
};

export async function cognito(action, body) {
  const res = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
    method: "POST",
    headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}` },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const type = String(data.__type || "").split("#").pop();
    const known = {
      NotAuthorizedException: notAuthorized(data.message),
      CodeMismatchException: "That code didn't match. Use the newest code from your app.",
      EnableSoftwareTokenMFAException: "That code didn't match. Use the newest code from your app.",
      InvalidPasswordException: data.message || "That password is too weak.",
      ExpiredCodeException: "That code has expired. Use the newest one.",
      TooManyRequestsException: "Too many tries. Wait a minute and try again.",
      LimitExceededException: "Too many tries. Wait a minute and try again.",
    };
    const error = new Error(known[type] || data.message || "Sign-in failed.");
    error.type = type;
    throw error;
  }
  return data;
}

// Cognito answers NotAuthorizedException for several different problems.
function notAuthorized(message = "") {
  if (/temporary password has expired/i.test(message)) return "Your invitation has expired. Ask an admin to send a new one.";
  if (/attempts exceeded/i.test(message)) return "Too many tries. Wait a few minutes and try again.";
  if (/disabled/i.test(message)) return "This account is turned off. Ask an admin.";
  if (/session/i.test(message)) return "Your sign-in timed out. Please enter your email and password again.";
  return "That email or password isn't right.";
}

export async function refreshTokens() {
  if (!session.refresh) return false;
  try {
    const data = await cognito("InitiateAuth", {
      AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: config.clientId, AuthParameters: { REFRESH_TOKEN: session.refresh },
    });
    session.save(data.AuthenticationResult);
    return true;
  } catch {
    return false;
  }
}
