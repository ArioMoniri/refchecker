import { Component } from 'react'
import { logger } from '../../utils/logger'
import Notice from './Notice'

/** One reference that cannot be drawn must not take the others with it. */
export default class CardBoundary extends Component {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error) {
    logger.error('CardBoundary', `Reference ${this.props.number} could not be drawn`, error)
  }

  componentDidUpdate(previous) {
    // A new result deserves a new try.
    if (this.state.failed && previous.resetOn !== this.props.resetOn) this.setState({ failed: false })
  }

  render() {
    if (!this.state.failed) return this.props.children
    const { number, title } = this.props
    return (
      <Notice tone="error" className="m-3" title={`Reference ${number} could not be shown`}>
        {typeof title === 'string' && title ? `“${title}”. ` : ''}
        Its stored result has a form this version cannot read. Re-verify it to replace the result.
      </Notice>
    )
  }
}
