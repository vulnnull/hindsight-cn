package main

import (
	"context"
	"fmt"
	"log"
	"math/rand"
	"os"

	hindsight "github.com/vectorize-io/hindsight/hindsight-clients/go"
)

func main() {
	apiURL := os.Getenv("HINDSIGHT_API_URL")
	if apiURL == "" {
		apiURL = "http://localhost:8888"
	}

	cfg := hindsight.NewConfiguration()
	cfg.Servers = hindsight.ServerConfigurations{{URL: apiURL}}
	client := hindsight.NewAPIClient(cfg)
	ctx := context.Background()
	sessionID := fmt.Sprintf("chat-%08x", rand.Uint32())

	// [docs:sessions-append]
	// Send the messages since the last append, in the OpenAI chat format your agent likely
	// keeps already, each with your own id: sending one again (a retry after a lost response)
	// stores nothing twice. The first append creates the session.
	opts := hindsight.NewSessionOptions()
	opts.SetThoughts(true)
	opts.SetDocument(true)

	text := func(s string) hindsight.Content1 { return hindsight.Content1{String: &s} }
	ask := hindsight.NewSessionMessage("1", "user")
	ask.SetContent(text("Half cents round the wrong way."))
	args := `{"path": "pay/rounding.py"}`
	call := hindsight.NewSessionMessage("2", "assistant")
	call.SetToolCalls([]hindsight.ToolCall{*hindsight.NewToolCall("t1",
		*hindsight.NewToolCallFunction("edit_file", hindsight.Arguments{String: &args}))})
	result := hindsight.NewSessionMessage("3", "tool")
	result.SetToolCallId("t1")
	result.SetContent(text("updated"))

	req := hindsight.NewSessionAppendRequest()
	req.SetSession(*opts)
	req.SetMessages([]hindsight.SessionMessage{*ask, *call, *result})
	appended, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
		SessionAppendRequest(*req).Execute()
	if err != nil {
		log.Fatalf("append: %v", err)
	}
	fmt.Println(appended.Thoughts, appended.Checking)
	// [/docs:sessions-append]

	// [docs:sessions-thoughts]
	// Thoughts come back with every append. `acked_thought` is the seq of the last thought you delivered:
	// the response carries the thoughts after it, so a thought is handed over until you confirm it.
	delivered := int32(0)
	poll := hindsight.NewSessionAppendRequest()
	poll.SetAckedThought(delivered)
	polled, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
		SessionAppendRequest(*poll).Execute()
	if err != nil {
		log.Fatalf("poll: %v", err)
	}
	for _, thought := range polled.Thoughts {
		fmt.Printf("#%d %s\n", thought.Number, thought.Text)
		delivered = thought.Seq
	}
	// [/docs:sessions-thoughts]

	// [docs:sessions-turn-end]
	// The end of a turn saves the conversation into the session's document
	// (`session:<id>` unless you named one), where memories are extracted from it.
	reply := hindsight.NewSessionMessage("4", "assistant")
	reply.SetContent(text("Fixed: half cents round down."))
	turn := hindsight.NewSessionAppendRequest()
	turn.SetMessages([]hindsight.SessionMessage{*reply})
	turn.SetTurnEnd(true)
	turn.SetAckedThought(delivered)
	if _, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
		SessionAppendRequest(*turn).Execute(); err != nil {
		log.Fatalf("turn end: %v", err)
	}
	// [/docs:sessions-turn-end]

	// [docs:sessions-get]
	// One session: its counts, what the agent is working on, and every thought with what the agent
	// said it did with it (used, already had it, all clear, or outdated).
	s, _, err := client.SessionsAPI.GetSession(ctx, "my-bank", sessionID).Execute()
	if err != nil {
		log.Fatalf("get: %v", err)
	}
	fmt.Println(s.GetRequest(), s.GetFiles(), s.GetOutcomes(), s.GetVerdicts())
	for _, thought := range s.Thoughts {
		verdict := "-"
		if fb, ok := thought.GetFeedbackOk(); ok && fb != nil {
			verdict = fb.Verdict
		}
		fmt.Printf("#%d [%s] %s %s\n", thought.Number, thought.Trigger, thought.Text, verdict)
	}
	// [/docs:sessions-get]

	// [docs:sessions-turns]
	// The turns in order, each typed by its role: what was said, the tools the assistant called,
	// and each tool's output. Read on from the last seq + 1 while More is true.
	page, _, err := client.SessionsAPI.ListSessionTurns(ctx, "my-bank", sessionID).
		FromSeq(1).Limit(100).Execute()
	if err != nil {
		log.Fatalf("turns: %v", err)
	}
	for _, item := range page.Items {
		switch {
		case item.UserTurn != nil:
			fmt.Println(item.UserTurn.Seq, "user:", item.UserTurn.GetContent())
		case item.AssistantTurn != nil:
			fmt.Println(item.AssistantTurn.Seq, "assistant:", item.AssistantTurn.GetContent(), len(item.AssistantTurn.ToolCalls), "tool calls")
		case item.ToolTurn != nil:
			fmt.Println(item.ToolTurn.Seq, "tool:", item.ToolTurn.GetContent())
		}
	}

	// Why each moment did or did not get a thought: the latest moments, and the steps behind each thought.
	detail, _, err := client.SessionsAPI.GetSession(ctx, "my-bank", sessionID).Execute()
	if err != nil {
		log.Fatalf("get: %v", err)
	}
	for _, moment := range detail.RecentMoments {
		fmt.Println(moment.At, moment.Trigger, moment.Moment, moment.Outcome)
	}
	for _, thought := range detail.Thoughts {
		fmt.Printf("#%d at %q\n", thought.Number, thought.GetMoment())
		if trace, ok := thought.GetTraceOk(); ok && trace != nil {
			for _, step := range trace.Steps {
				fmt.Printf("  %s (%dms): %s\n", step.Kind, step.Ms, step.GetDetail())
			}
		}
	}
	// [/docs:sessions-turns]

	// [docs:sessions-search]
	// The turns of the bank's sessions whose words match, best first, with the words around each
	// match. Filter by session, by time (From / To) and by role.
	found, _, err := client.SessionsAPI.SearchSessions(ctx, "my-bank").
		Q("half cents rounding").Role("user").Limit(25).Execute()
	if err != nil {
		log.Fatalf("search: %v", err)
	}
	for _, hit := range found.Hits {
		fmt.Println(hit.SessionId, hit.Seq, hit.Role, hit.Snippet)
	}
	// [/docs:sessions-search]

	// [docs:sessions-update]
	// Change a session's flags later: here, stop the thoughts and keep saving the conversation.
	flags := hindsight.SessionUpdateRequest{}
	flags.SetThoughts(false)
	updated, _, err := client.SessionsAPI.UpdateSession(ctx, "my-bank", sessionID).
		SessionUpdateRequest(flags).Execute()
	if err != nil {
		log.Fatalf("update: %v", err)
	}
	fmt.Println(updated.Settings.GetDocument(), updated.Settings.GetThoughts(), updated.Settings.GetDropSavedTurns(), updated.Settings.GetIndexToolOutput())
	// [/docs:sessions-update]

	// [docs:sessions-list]
	sessions, _, err := client.SessionsAPI.ListSessions(ctx, "my-bank").Limit(20).Execute()
	if err != nil {
		log.Fatalf("list: %v", err)
	}
	for _, s := range sessions.Items {
		fmt.Println(s.SessionId, s.GetLastEventAt(), s.ThoughtCount)
	}
	// [/docs:sessions-list]


	// [docs:sessions-delete]
	// Deletes the session. The document it saved stays: that is memory now.
	if _, _, err := client.SessionsAPI.DeleteSession(ctx, "my-bank", sessionID).Execute(); err != nil {
		log.Fatalf("delete: %v", err)
	}
	// [/docs:sessions-delete]

	client.BanksAPI.DeleteBank(ctx, "my-bank").Execute()
}
