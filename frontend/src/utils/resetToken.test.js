import { describe, it, expect, vi } from 'vitest';
import { takeResetToken } from './resetToken';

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
});
