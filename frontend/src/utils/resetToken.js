// Takes the token out of a password reset link and scrubs it from the address
// bar. This runs on import, and index.jsx imports it so that it happens before
// Sentry starts and records the page URL.
//
// Links carry the token in the fragment (#token=), which browsers never send to
// the server, so it stays out of access logs. The query string is still read for
// links emailed before that change.
export function takeResetToken(location = window.location, history = window.history) {
    if (location.pathname !== '/reset-password') return null;

    const token = new URLSearchParams(location.hash.slice(1)).get('token')
        || new URLSearchParams(location.search).get('token');
    if (token) history.replaceState(history.state, '', location.pathname);
    return token;
}

export const resetToken = takeResetToken();
