import {
  Activity,
  BookOpen,
  Bot,
  Brain,
  BrainCircuit,
  Braces,
  CalendarDays,
  Combine,
  Database,
  Lightbulb,
  FileText,
  FolderTree,
  Footprints,
  Gauge,
  Gavel,
  Earth,
  HeartPulse,
  History,
  House,
  Layers,
  LayoutDashboard,
  LayoutGrid,
  Library,
  Link2,
  List,
  ListTree,
  Orbit,
  PieChart,
  Route,
  ScanSearch,
  ScrollText,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Table2,
  Tag,
  Tags,
  TextSearch,
  Users,
  Waypoints,
  Webhook,
  type LucideIcon,
} from "lucide-react";

/**
 * The one place a feature's icon is chosen. Every icon that stands for a feature,
 * a sub-feature, a kind of data or a view mode comes from here — the sidebar, tab
 * rows, card headings, empty states, dialogs — so a thing looks the same wherever
 * it shows up.
 *
 * Two rules, both enforced by tests/lib/feature-icons.test.ts:
 * - no two keys share an icon;
 * - no other file imports one of these icons from lucide-react, so an icon that
 *   means a feature is never reused raw for something else.
 *
 * A screen that shows a feature again (a knowledge bank's documents, the Pages tab
 * inside Pages) reuses that feature's key instead of adding a new one.
 */
export const FEATURE_ICONS = {
  home: House,

  // Bank kinds
  memoryBanks: BrainCircuit,
  knowledgeBanks: Library,

  // Memories and their kinds
  memories: Database,
  worldFacts: Earth,
  experience: Footprints,
  observations: Lightbulb,
  observationScopes: Tags,
  consolidation: Combine,
  links: Link2,

  // Pages
  pages: BookOpen,
  mentalModels: Brain,
  observationTree: ListTree,
  treeFiles: FolderTree,

  recall: ScanSearch,
  reflect: Sparkles,
  directives: Gavel,
  entities: Users,
  knowledgeSearch: TextSearch,

  // Documents and what they hold
  documents: FileText,
  chunks: Layers,
  tags: Tag,
  metadata: Braces,
  history: History,
  retainTraces: Route,
  memoryComposition: PieChart,

  // Bank configuration
  bankConfiguration: Settings,
  general: LayoutDashboard,
  operations: Activity,
  health: HeartPulse,
  memoryDefense: ShieldCheck,
  configuration: SlidersHorizontal,
  webhooks: Webhook,
  auditLogs: ScrollText,
  llmRequests: Bot,

  // View modes
  constellation: Orbit,
  relations: Waypoints,
  table: Table2,
  list: List,
  grid: LayoutGrid,
  timeline: CalendarDays,
  dashboard: Gauge,
} satisfies Record<string, LucideIcon>;
