import { useEffect } from 'react';

/**
 * Cho phần tử không phải <button> dùng được bằng bàn phím: Enter hoặc phím cách chạy đúng onClick.
 * Dùng kèm role="button" và tabIndex={0}.
 */
export function pressOnEnter(event) {
  if (event.target !== event.currentTarget) return;
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  event.currentTarget.click();
}

/** Đưa con trỏ vào hộp thoại khi mở, đóng bằng phím Escape, rồi trả con trỏ về nút đã mở nó. */
export function useDialog(isOpen, onClose) {
  useEffect(() => {
    if (!isOpen) return undefined;
    const opener = document.activeElement;
    const dialog = [...document.querySelectorAll('[role="dialog"]')].pop();
    if (dialog && !dialog.contains(opener)) {
      dialog.setAttribute('tabindex', '-1');
      dialog.focus();
    }
    const onKeyDown = (event) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
    // onClose thường là hàm tạo mới mỗi lần vẽ lại, chỉ cần theo isOpen
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);
}
