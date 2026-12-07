export type SamplingStrategy = 'member_list' | 'rank_list' | 'active_threads';
export type DistanceMetric = 'hellinger' | 'jsd' | 'aitchison' | 'cosine';
export type WeightMode = 'tfidf' | 'count' | 'proportion' | 'binary';
export type EmbeddingMethod = 'ca' | 'mds';
export type SearchKind = 'users' | 'threads' | 'posts';
export type UserOrder = 'fetched_at' | 'post_num' | 'fan_num' | 'age' | 'name';

export interface ForumAnalyzeRequest {
  forum_name: string;
  strategy: SamplingStrategy;
  pages: number;
  level_to_out: number;
  level_to_valid: number;
  max_members: number;
  with_ai: boolean;
  refresh: boolean;
  restart: boolean;
  max_age_hours: number;
}

export interface UserAnalyzeRequest {
  identifier: string;
  thread_pages: number;
  post_pages: number;
  follow_forum_pages: number;
  with_ai: boolean;
  refresh: boolean;
  restart: boolean;
  max_age_hours: number;
}

export interface FamilyAnalyzeRequest {
  center_forum: string;
  forums: string[];
  discover: number;
  match: string;
  pages: number;
  sample_per_forum: number;
  level_valid: number;
  distance_metric: DistanceMetric;
  weight: WeightMode;
  embedding_method: EmbeddingMethod;
  cluster_threshold: number;
  manual_center: string;
  axes: string[];
  dims: number;
  min_share: number;
  min_count: number;
  centrifugality_k: number;
  exclude_stopwords?: boolean;
  extra_stopwords?: string[];
  max_samples_per_forum?: number;
  refresh: boolean;
  restart: boolean;
  max_age_hours: number;
}

export interface MemberHistoryRequest {
  forum_name: string;
  cohorts: number;
  sample_per_cohort: number;
  max_pages: number;
  follow_forum_pages: number;
  level_valid: number;
  refresh: boolean;
  restart: boolean;
  max_age_hours: number;
}

export interface ActivityHistoryRequest {
  forum_name: string;
  start: string;
  end: string;
  segments: number;
  max_pages: number;
  max_threads: number;
  with_comments: boolean;
  comment_limit: number;
  max_reply_pages: number;
  activity_window_hours: number;
  sample_per_period: number;
  follow_forum_pages: number;
  level_valid: number;
  refresh: boolean;
  restart: boolean;
  max_age_hours: number;
}

export interface DrilldownRequest {
  sub_forum_name: string;
  level_valid: number;
  save: boolean;
}

export interface SqlRequest {
  sql: string;
  limit: number;
}

export interface ForumSnapshotMeta {
  snapshot_id: string;
  forum_name: string;
  fid: number;
  sampling_strategy: SamplingStrategy;
  pages_requested: number;
  level_to_out: number;
  level_to_valid: number;
  total_sampled_users: number;
  valid_users: number;
  hidden_users: number;
  filtered_low_level_users: number;
  failed_users: number;
  parent_snapshot_id: string | null;
  created_at: string;
}

export interface RelatedForumStat {
  fname: string;
  user_count: number;
  coverage: number;
  ci_low: number;
  ci_high: number;
  total_exp: number;
  mean_exp: number;
  mean_level: number;
  median_level: number;
  exp_weighted_affinity: number;
}

export interface NetworkCentrality {
  fname: string;
  user_count: number;
  degree: number;
  weighted_degree: number;
}

export interface CooccurrenceEdge {
  source: string;
  target: string;
  co_users: number;
  jaccard: number;
  pmi: number;
  lift: number;
}

export interface ForumReport {
  meta: ForumSnapshotMeta;
  summary: {
    valid_user_count: number;
    privacy_hidden_rate: number;
    shannon_entropy_bits: number;
    pielou_evenness: number;
    hhi_concentration: number;
    target_level_gini: number;
    exp_gini: number;
    ip_entropy_bits: number;
  };
  distributions: {
    target_level_stats: Record<string, number>;
    age_stats: Record<string, number>;
    followed_forum_count_stats: Record<string, number>;
    level_distribution: Record<string, number>;
    gender_distribution: Record<string, number>;
    ip_distribution: Record<string, number>;
    user_tiers: Record<string, number>;
  };
  related_forums: RelatedForumStat[];
  cooccurrence_edges: CooccurrenceEdge[];
  network_centrality: NetworkCentrality[];
}

export interface ForumCollectResponse {
  snapshot_id: string;
  report: ForumReport;
  ai_analysis: Record<string, unknown> | null;
}

export interface CompareItem {
  fname: string;
  count_a: number;
  rate_a: number;
  count_b: number;
  rate_b: number;
  diff_pp: number;
  log2_odds_ratio: number;
  chi2_stat: number;
  p_value: number;
  q_value_fdr: number;
  significant: boolean;
}

export interface ForumComparisonReport {
  forum_a: string;
  forum_b: string;
  n_a: number;
  n_b: number;
  cosine_similarity: number;
  jensen_shannon_divergence: number;
  items: CompareItem[];
}

export interface FamilyReport {
  forums: string[];
  pairwise_affinity: Array<{
    a: string;
    b: string;
    cosine: number;
    jsd_similarity: number;
    bhattacharyya: number;
  }>;
  distance_metric: DistanceMetric;
  distance_matrices: Record<string, number[][]>;
  embedding: {
    method: EmbeddingMethod;
    coordinates: Record<string, number[]>;
    explained: number[];
  };
  clusters: Record<string, number>;
  centrality: Array<{
    forum: string;
    weighted_degree: number;
    eigenvector: number;
  }>;
  center: string;
  center_method: string;
  center_margin?: number;
  cohesion_hub?: string;
  cohesion_scores?: Record<string, number>;
  distance_to_center?: Record<string, number>;
  axes: string[];
  axis_coordinates: Record<string, number[]>;
  center_axis: number[];
  axis_delta_from_center?: Record<string, number[]>;
  axis_polarity?: Record<string, { polarity: number; participation: number; stance: string }>;
  internal_follow_matrix?: Array<Array<number | null>>;
  internal_relations?: Array<{
    a: string;
    b: string;
    a_to_b: number;
    b_to_a: number;
    mutual: number;
    asymmetry: number;
    external_similarity: number;
    rivalry_score: number;
    relation: 'rivalry' | 'dependency' | 'ally' | 'neutral';
  }>;
  centrifugality: Array<{
    forum: string;
    distance_to_centroid: number;
    score: number;
    is_outlier: boolean;
    belongingness?: number;
    valid_members?: number;
    sampling_noise_floor?: number;
    low_sample_warning?: boolean;
    status?: 'core' | 'peripheral' | 'outsider';
  }>;
  centrifugality_threshold: number;
  selected_dimensions?: number;
  excluded_stopwords?: string[];
  skipped_forums?: string[];
}

export interface HistoryReport {
  forum_name: string;
  cohorts: string[];
  cohort_member_counts: number[];
  cohort_sampled: number[];
  contexts: string[];
  /** 行 = cohort，列 = contexts（与 contexts 一一对应） */
  timeline: number[][];
  drift: number[];
  similarity_to_overall: number[];
  rising: Array<{ fname: string; delta: number; start: number; end: number }>;
  declining: Array<{ fname: string; delta: number; start: number; end: number }>;
  overall_top: Array<{ fname: string; share: number }>;
  note: string;
}

export interface UserReport {
  profile: {
    user_id: number;
    portrait: string;
    user_name: string;
    nick_name: string;
    gender: string;
    age: number;
    ip_location: string;
    sign: string;
    post_num: number;
    thread_num: number;
    fan_num: number;
    follow_num: number;
    forum_num: number;
    is_vip: boolean;
    fetched_at: string;
  };
  forum_interests: {
    followed_forum_count: number;
    forum_interest_entropy: number;
    forum_interest_evenness: number;
    forum_exp_gini: number;
    forum_exp_hhi: number;
    top_followed_forums: Array<{ fname: string; level: number; exp: number }>;
    active_posting_forums: Array<{ fname: string; count: number }>;
  };
  temporal_dynamics: {
    total_collected_threads: number;
    total_collected_posts: number;
    comment_ratio: number;
    nocturnal_ratio: number;
    peak_hour_cst: number;
    burstiness: number;
    active_span_days: number;
    hourly_activity: number[];
    weekday_activity: number[];
    heatmap_7x24: number[][];
  };
  textual_features: {
    text_length_stats: Record<string, number>;
    type_token_ratio: number;
    question_rate: number;
    exclamation_rate: number;
    rich_media_rate: number;
    /** Counter.most_common() 的 [词, 次数] 二元组 */
    top_keywords: Array<[string, number]>;
  };
  social_capital?: {
    avg_thread_views: number;
    avg_thread_replies: number;
    avg_thread_agree: number;
    following_count: number;
    follower_count: number;
    follower_following_ratio: number;
    mutual_follow_count: number;
    reciprocity_rate: number;
  };
}

export interface ArchiveStats {
  users: number;
  forum_snapshots: number;
  distinct_forums: number;
  user_follow_forums: number;
  user_threads: number;
  user_posts: number;
  activity_events: number;
  ai_analyses: number;
  cache_entries: number;
  unfinished_runs: number;
  fts_enabled?: boolean;
}
