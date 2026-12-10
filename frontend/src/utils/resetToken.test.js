import { describe, it, expect, vi } from 'vitest';
import { takeResetToken, reloadOnNewResetLink } from './resetToken';

const at = (url) => new URL(url, 'https://golf.example.com');

describe('takeResetToken', () => {
    it('reads the token from the fragment and scrubs the address bar', () => {
        const history = { state: null, replaceState: vi.fn() };

        expect(takeResetToken(at('/reset-password#token=abc123'), history)).toBe('abc123');
        expect(history.replaceState).toHaveBeenCalledWith(null, '', '/reset-password');
    });

    it('still accepts a token in the query string', () => {
        const history = { state: null, replaceState: vi.fn() };

        expect(takeResetToken(at('/reset-password?token=abc123'), history)).toBe('abc123');
        expect(history.replaceState).toHaveBeenCalledWith(null, '', '/reset-password');
    });

    it('returns null when the link has no token', () => {
        const history = { state: null, replaceState: vi.fn() };

        expect(takeResetToken(at('/reset-password'), history)).toBeNull();
        expect(history.replaceState).not.toHaveBeenCalled();
    });

    it('leaves other pages alone', () => {
        const history = { state: null, replaceState: vi.fn() };

        expect(takeResetToken(at('/map#token=abc123'), history)).toBeNull();
        expect(history.replaceState).not.toHaveBeenCalled();
    });

    it.each(['/reset-password/', '/Reset-Password'])('accepts the path variant %s', (path) => {
        const history = { state: null, replaceState: vi.fn() };

        expect(takeResetToken(at(`${path}#token=abc123`), history)).toBe('abc123');
    });
});

describe('reloadOnNewResetLink', () => {
    const location = (url) => Object.assign(at(url), { reload: vi.fn() });

    it('reloads when a token arrives on the reset page', () => {
        const loc = location('/reset-password#token=new');
        reloadOnNewResetLink(loc);

        expect(loc.reload).toHaveBeenCalled();
    });

    it.each(['/reset-password#other', '/map#token=new'])('does not reload for %s', (url) => {
        const loc = location(url);
        reloadOnNewResetLink(loc);

        expect(loc.reload).not.toHaveBeenCalled();
    });
});
