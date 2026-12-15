import type { RecommendationSetData } from './recommendation'
import type { AnalysisTrace } from './analysis'

export interface ClarificationQuestion {
  id: string
  label: string
  placeholder: string
  target_field?: 'learning_goal' | null
}

export interface ClarificationFormData {
  id: string
  intro: string
  questions: ClarificationQuestion[]
  can_recommend: boolean
}

export interface ClarificationSubmission {
  form_id: string
  answers: Record<string, string>
  additional_notes: string
  direct: boolean
}

export interface ConversationSummary {
  id: string
  title: string
  created_at: string
  updated_at: string
  archived_at: string | null
}

export interface MessageDto {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  message_type: 'text' | 'recommendation' | 'path' | 'system'
  structured_payload: {
    recommendation_set_id?: string
    analysis?: AnalysisTrace
    clarification_form?: ClarificationFormData
  } | null
  created_at: string
}

export interface WorkspaceMessage extends MessageDto {
  pending?: boolean
  failed?: boolean
  stopped?: boolean
  errorMessage?: string
  actionError?: string
  analysis?: AnalysisTrace
  analysisReceivedAt?: number
  recommendation?: RecommendationSetData
  clarificationResponse?: ClarificationSubmission
}

export type StreamStatus = 'idle' | 'understanding' | 'retrieving' | 'organizing' | 'complete' | 'error'

export interface StreamEvent {
  event: string
  data: Record<string, unknown>
}

export interface ConversationConstraints {
  only_available: boolean
  difficulty: string | null
  excluded_terms: string[]
  learning_need?: {
    pending_form?: ClarificationFormData | null
    exam_type?: '408' | 'kaoyan_other' | null
    exam_subjects?: string[]
    preparation_stage?: '准备' | '基础' | '强化' | '冲刺' | null
    weak_subjects?: string[]
    target_exam_year?: number | null
  }
}
