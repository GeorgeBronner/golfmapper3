// Keep first: strips the password reset token from the URL before anything records it.
import { resetToken } from './utils/resetToken';
import React from 'react';
import ReactDOM from 'react-dom/client';
import './index.css';
import App from './components/App.jsx';
import AuthProvider from './components/AuthProvider.jsx';
import ErrorBoundary from './components/ErrorBoundary.jsx';
import 'bootstrap/dist/css/bootstrap.min.css';
import * as Sentry from "@sentry/react";
import { API_BASE_URL } from './config';

Sentry.init({
    // Built bundles keep Sentry's default environment; only the Vite dev server is tagged.
    environment: import.meta.env.DEV ? "development" : undefined,
    dsn: import.meta.env.VITE_SENTRY_DSN,
    // Tracing and replay read the browser's performance entries, which keep the
    // original URL even after it is scrubbed, so both stay off for reset links.
    integrations: resetToken ? [] : [
        Sentry.browserTracingIntegration(),
        Sentry.replayIntegration(),
    ],
    tracesSampleRate: 0.1,
    tracePropagationTargets: ["localhost", API_BASE_URL],
    // Session Replay
    replaysSessionSampleRate: 0.1,
    replaysOnErrorSampleRate: 1.0,
});

const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(
    <React.StrictMode>
        <ErrorBoundary>
            <AuthProvider>
                <App />
            </AuthProvider>
        </ErrorBoundary>
    </React.StrictMode>
);