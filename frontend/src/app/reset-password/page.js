'use client';

import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import styles from '../../styles/Auth.module.css';
import { resetPassword } from '../../services/authService';

export default function ResetPassword() {
  const [token, setToken] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [isLoading, setIsLoading] = useState(false);

  useEffect(() => {
    const value = new URLSearchParams(window.location.hash.slice(1)).get('rt');
    // Xóa token khỏi thanh địa chỉ ngay sau khi đọc để giảm rủi ro lộ token.
    window.history.replaceState({}, document.title, window.location.pathname);
    if (value) setToken(value);
    else setError('This reset link is invalid. Please request a new one.');
  }, []);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setIsLoading(true);
    try {
      await resetPassword(token, password);
      setSuccess('Your password has been changed. You can sign in now.');
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Something went wrong. Please try again.');
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className={styles.authContainer} lang="en">
      <div className={styles.authCard}>
        <div className={styles.authLogo}>
          <div className={styles.logoOrb}>
            <img src="/logo.png" alt="RAG Chat Logo" className={styles.logoImage} />
          </div>
        </div>

        <h1 className={styles.authTitle}>Choose a new password</h1>
        <p className={styles.authSubtitle}>You will be signed out on every device.</p>

        {error && <div className={styles.errorMessage} role="alert">{error}</div>}
        {success && <div className={styles.successMessage} role="status">{success}</div>}

        <form className={styles.authForm} onSubmit={handleSubmit}>
          <div className={styles.inputGroup}>
            <label className={styles.inputLabel} htmlFor="auth-password">New password</label>
            <input
              id="auth-password"
              autoComplete="new-password"
              type="password"
              className={styles.authInput}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              disabled={isLoading || !token || !!success}
            />
          </div>

          <button type="submit" className={styles.submitButton} disabled={isLoading || !token || !!success}>
            {isLoading ? 'Saving...' : 'Save password'}
          </button>
        </form>

        <div className={styles.authFooter}>
          <Link href="/signin" className={styles.linkBtn}>Back to sign in</Link>
        </div>
      </div>
    </div>
  );
}
