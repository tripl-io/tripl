"""Symmetric encryption helpers for at-rest secrets.

Delegates ``encrypt_value`` and ``decrypt_value`` to the first extension's
:meth:`~tripl.extensions.Extension.secret_cipher`, or :data:`DEFAULT_CIPHER`
(Fernet under ``ENCRYPTION_KEY``). Every stored secret is listed in
:mod:`tripl.services.settings.stored_secrets`.

With an empty ``ENCRYPTION_KEY`` the default cipher stores values as plaintext.
Outside debug mode, :meth:`FernetCipher.check` refuses an empty or invalid key,
so :func:`check_cipher` stops both the API and the worker from starting without
one (and ``Settings.assert_production_ready()`` checks the same rule).
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

from cryptography.fernet import Fernet, InvalidToken

from tripl import extensions
from tripl.config import encryption_key_problem, settings

if TYPE_CHECKING:
    from tripl.extensions import Extension


class SecretCipher(Protocol):
    """Cipher interface for stored secrets (text in, text out).

    Never called with empty strings. ``decrypt`` must raise
    :class:`~cryptography.fernet.InvalidToken` (or subclass) for unreadable
    ciphertext; other exceptions propagate as operational errors.
    """

    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, token: str) -> str: ...

    def check(self) -> None:
        """Prove the cipher usable, or raise. Run once when the API and the worker start."""
        ...


@lru_cache(maxsize=1)
def _fernet() -> Fernet | None:
    if not settings.encryption_key:
        return None
    return Fernet(settings.encryption_key.encode())


class FernetCipher:
    """Community's cipher: Fernet under ``ENCRYPTION_KEY``, passthrough without one."""

    def encrypt(self, plaintext: str) -> str:
        f = _fernet()
        if f is None:
            return plaintext
        return f.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        f = _fernet()
        if f is None:
            return token
        return f.decrypt(token.encode()).decode()

    def check(self) -> None:
        """Refuse an empty or invalid ``ENCRYPTION_KEY`` outside debug mode."""
        if settings.debug:
            return
        problem = encryption_key_problem(settings.encryption_key)
        if problem is not None:
            raise ValueError(problem)


#: The cipher in force when no extension supplies one.
DEFAULT_CIPHER = FernetCipher()

# The cipher chosen for one list of loaded extensions. Keyed on the list object
# itself, so ``override_extensions`` (which swaps the list) makes it choose again.
_chosen: tuple[list[Extension], SecretCipher] | None = None


def active_cipher() -> SecretCipher:
    """The first extension's cipher, else :data:`DEFAULT_CIPHER`. Chosen once."""
    global _chosen
    loaded = extensions.extensions()
    if _chosen is not None and _chosen[0] is loaded:
        return _chosen[1]
    cipher: SecretCipher = DEFAULT_CIPHER
    for extension in loaded:
        supplied = extension.secret_cipher()
        if supplied is not None:
            cipher = supplied
            break
    _chosen = (loaded, cipher)
    return cipher


def reset_cipher_cache() -> None:
    """Forget the chosen cipher and the Fernet key (tests, after changing settings)."""
    global _chosen
    _chosen = None
    _fernet.cache_clear()


def check_cipher() -> None:
    """Refuse to start when the active cipher cannot work.

    Runs once at API and worker startup: the default cipher refuses an empty or
    invalid ``ENCRYPTION_KEY`` outside debug mode; an extension's cipher runs
    its own check. Raises ``RuntimeError`` naming the failure, so a cipher must
    never put key material in its exception text.
    """
    try:
        # Inside: building an extension's cipher can fail too (its configuration).
        active_cipher().check()
    except Exception as exc:
        raise RuntimeError(
            f"Secret encryption startup check failed: {type(exc).__name__}: {exc}"
        ) from exc


def encrypt_value(value: str) -> str:
    """Encrypt ``value``; empty in, empty out."""
    if not value:
        return ""
    return active_cipher().encrypt(value)


def decrypt_value(value: str) -> str:
    """Reverse of :func:`encrypt_value`; empty in, empty out.

    Returns input unchanged under ``DEFAULT_CIPHER`` when no key is set. Raises
    ``InvalidToken`` when ciphertext is corrupt or encrypted under an unknown
    key.
    """
    if not value:
        return ""
    return active_cipher().decrypt(value)


__all__ = [
    "DEFAULT_CIPHER",
    "FernetCipher",
    "InvalidToken",
    "SecretCipher",
    "active_cipher",
    "check_cipher",
    "decrypt_value",
    "encrypt_value",
    "reset_cipher_cache",
]
