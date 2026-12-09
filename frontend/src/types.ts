export type Outcome = 'passed' | 'violation' | 'review' | 'error'
export type MediaType = 'extended' | 'news' | 'thematic' | 'other'
export type DocKind = 'regulation' | 'agreement' | 'project' | 'report' | 'financial'
export interface Reference { document: string; locator: string; quote: string }
export interface Check { name: string; status: Outcome; expected?: string | number | null; actual?: string | number | null; reason: string; timestamp?: number | null; quote?: string | null; reference?: Reference | null }
export interface Criteria { region: string; year: number; material_count: number | null; total_duration_sec: number | null; min_duration_by_type: Partial<Record<MediaType, number>>; topics: string[]; references: Reference[] }
export interface Result { status: Outcome; duration_sec: number; topic: string; summary: string; transcript: {start: number; end: number; text: string}[]; checks: Check[] }
export interface StoredFile { id: string; kind: DocKind | 'media'; original_name: string; size: number; title: string; declared_type: MediaType; status: string; error: string | null; result: Result | null; url: string }
export interface Stats {total: number; processed: number; passed: number; violation: number; review: number; error: number; duration_sec: number; violations_total: number}
export interface Report { id: string; organization: string; project: string; month: number; year: number; created_at: string; status: string; mode: string; confirmed: boolean; error: string | null; stats: Stats; criteria: Criteria | null; warnings: string[]; document_checks: Check[]; aggregate_checks: Check[]; documents: StoredFile[]; materials: StoredFile[] }
