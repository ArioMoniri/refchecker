import { useEffect, useState } from 'react'
import { useAuthStore } from '../../stores/useAuthStore'
import { GitHubLogo } from '../common/BrandIcons'
import { LogoMark, Spinner } from '../common/Icon'
import Notice from '../common/Notice'

/**
 * Login page shown when the user is not authenticated.
 * Renders sign-in buttons only for providers returned by the server.
 */
export default function LoginPage() {
  const { providers, loginWithGoogle, loginWithGithub, loginWithMicrosoft, loginWithChatGPT, error } = useAuthStore()
  const [isRedirecting, setIsRedirecting] = useState(false)
  const [redirectTarget, setRedirectTarget] = useState(null)

  // Back from the provider's page, the browser may show this page as it was left.
  useEffect(() => {
    const reset = (e) => { if (e.persisted) setIsRedirecting(false) }
    window.addEventListener('pageshow', reset)
    return () => window.removeEventListener('pageshow', reset)
  }, [])

  const handleGoogle = () => {
    setIsRedirecting(true)
    setRedirectTarget('google')
    loginWithGoogle()
  }

  const handleGithub = () => {
    setIsRedirecting(true)
    setRedirectTarget('github')
    loginWithGithub()
  }

  const handleMicrosoft = () => {
    setIsRedirecting(true)
    setRedirectTarget('microsoft')
    loginWithMicrosoft()
  }

  const handleChatGPT = () => {
    setIsRedirecting(true)
    setRedirectTarget('chatgpt')
    loginWithChatGPT()
  }

  return (
    <main className="flex items-center justify-center min-h-screen p-4" style={{ backgroundColor: 'var(--color-bg-primary)' }}>
      <div className="w-full rc-card p-8 flex flex-col gap-5" style={{ maxWidth: 432 }}>
        <div className="flex items-center gap-3">
          <LogoMark size={40} />
          <div>
            <h1 className="rc-paper-title">RefChecker</h1>
            <p className="text-[13px]" style={{ color: 'var(--color-text-secondary)' }}>Sign in to check paper references</p>
          </div>
        </div>

        <div className="space-y-2 text-[13px]" style={{ color: 'var(--color-text-secondary)' }}>
          <h2 className="rc-section-title">Verify citations against real sources</h2>
          <p>
            RefChecker helps researchers inspect paper references, compare citations with
            authoritative sources, and spot missing, broken, or potentially hallucinated
            references before publication or review.
          </p>
          <p>
            It supports URL, arXiv, file, and pasted-text workflows and uses configurable
            LLM backends to assist with parsing and verification.
          </p>
          <a href="https://github.com/markrussinovich/refchecker" target="_blank" rel="noopener noreferrer" className="inline-block">
            View the project on GitHub
          </a>
        </div>

        {error && <Notice tone="error">{error}</Notice>}

        {/* Sign-in buttons */}
        <div className="flex flex-col gap-2">
          {providers.length === 0 ? (
            <p className="text-sm text-left" style={{ color: 'var(--color-text-secondary)' }}>
              No OAuth providers are configured. Contact your administrator.
            </p>
          ) : (
            <>
              {providers.includes('google') && (
                <SignInButton
                  onClick={handleGoogle}
                  loading={isRedirecting && redirectTarget === 'google'}
                  disabled={isRedirecting}
                  label="Continue with Google"
                  icon={<GoogleIcon />}
                />
              )}
              {providers.includes('github') && (
                <SignInButton
                  onClick={handleGithub}
                  loading={isRedirecting && redirectTarget === 'github'}
                  disabled={isRedirecting}
                  label="Continue with GitHub"
                  icon={<GitHubLogo size={18} />}
                />
              )}
              {providers.includes('microsoft') && (
                <SignInButton
                  onClick={handleMicrosoft}
                  loading={isRedirecting && redirectTarget === 'microsoft'}
                  disabled={isRedirecting}
                  label="Continue with Microsoft"
                  icon={<MicrosoftIcon />}
                />
              )}
              {providers.includes('chatgpt') && (
                <SignInButton
                  onClick={handleChatGPT}
                  loading={isRedirecting && redirectTarget === 'chatgpt'}
                  disabled={isRedirecting}
                  label="Continue with ChatGPT"
                  icon={null}
                />
              )}
            </>
          )}
        </div>

        {/* Sign-up affordance: OAuth first-login creates the account, so there
            is no separate form — make that explicit instead of leaving "Sign in"
            looking like an existing-account-only flow (R26). */}
        {providers.length > 0 && (
          <p
            className="rc-hint"
          >
            New here? Continue with any provider above — your account is created automatically on first sign-in.
          </p>
        )}

        <p
          className="rc-hint"
        >
          By signing in you agree to use this service for research purposes.
        </p>

        <p
          className="rc-hint"
        >
          Note: any LLM keys you enter are retrieved from the encrypted browser cache and only kept in
          memory on the server while handling requests; they are not stored in the local database or on the server.
        </p>
      </div>
    </main>
  )
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

function SignInButton({ onClick, loading, disabled, label, icon }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} className="rc-btn rc-btn-form rc-btn-outline rc-control w-full" style={{ height: 40 }}>
      {loading ? <Spinner /> : icon}
      <span>{loading ? 'Redirecting' : label}</span>
    </button>
  )
}

function GoogleIcon() {
  return (
    <svg className="w-[18px] h-[18px] flex-shrink-0" viewBox="0 0 24 24">
      <path
        d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"
        fill="#4285F4"
      />
      <path
        d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
        fill="#34A853"
      />
      <path
        d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"
        fill="#FBBC05"
      />
      <path
        d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"
        fill="#EA4335"
      />
    </svg>
  )
}

function MicrosoftIcon() {
  return (
    <svg className="w-[18px] h-[18px] flex-shrink-0" viewBox="0 0 24 24">
      <path d="M11.4 2H2v9.4h9.4V2z" fill="#F25022" />
      <path d="M22 2h-9.4v9.4H22V2z" fill="#7FBA00" />
      <path d="M11.4 12.6H2V22h9.4v-9.4z" fill="#00A4EF" />
      <path d="M22 12.6h-9.4V22H22v-9.4z" fill="#FFB900" />
    </svg>
  )
}
