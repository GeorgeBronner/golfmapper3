// Takes the token out of a password reset link and scrubs it from the address
// bar. This runs on import, and index.jsx imports it so that it happens before
// Sentry starts and records the page URL.
//
// Links carry the token in the fragment (#token=), which browsers never send to
// the server, so it stays out of access logs. The query string is still read for
// links emailed before that change.

// The router ignores case and trailing slashes, so match the same way.
const isResetPage = (pathname) => pathname.replace(/\/+$/, '').toLowerCase() === '/reset-password';

export function takeResetToken(location = window.location, history = window.history) {
    if (!isResetPage(location.pathname)) return null;

    const token = new URLSearchParams(location.hash.slice(1)).get('token')
        || new URLSearchParams(location.search).get('token');
    if (token) history.replaceState(history.state, '', location.pathname);
    return token;
}

// Pasting a reset link into a tab already on this page only changes the
// fragment, which doesn't reload. Reload so the new token is picked up.
export function reloadOnNewResetLink(location = window.location) {
    if (isResetPage(location.pathname) && new URLSearchParams(location.hash.slice(1)).has('token')) {
        location.reload();
    }
}

export const resetToken = takeResetToken();
window.addEventListener('hashchange', () => reloadOnNewResetLink());
