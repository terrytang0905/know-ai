package connectors

import (
	"fmt"
	"strings"
)

// FeishuBlockType constants matching Feishu / Lark Docx OpenAPI v1 block_type definitions.
const (
	FeishuBlockPage      = 1
	FeishuBlockText      = 2
	FeishuBlockHeading1  = 3
	FeishuBlockHeading2  = 4
	FeishuBlockHeading3  = 5
	FeishuBlockHeading4  = 6
	FeishuBlockHeading5  = 7
	FeishuBlockHeading6  = 8
	FeishuBlockHeading7  = 9
	FeishuBlockHeading8  = 10
	FeishuBlockHeading9  = 11
	FeishuBlockBullet    = 12
	FeishuBlockOrdered   = 13
	FeishuBlockCode      = 14
	FeishuBlockQuote     = 15
	FeishuBlockTodo      = 17
	FeishuBlockCallout   = 19
	FeishuBlockDivider   = 22
	FeishuBlockTable     = 31
	FeishuBlockTableCell = 32
)

// FeishuBlock represents a Docx block returned by GET /open-apis/docx/v1/documents/{document_id}/blocks.
type FeishuBlock struct {
	BlockID   string             `json:"block_id"`
	ParentID  string             `json:"parent_id,omitempty"`
	Children  []string           `json:"children,omitempty"`
	BlockType int                `json:"block_type"`
	Page      *FeishuTextBody    `json:"page,omitempty"`
	Text      *FeishuTextBody    `json:"text,omitempty"`
	Heading1  *FeishuTextBody    `json:"heading1,omitempty"`
	Heading2  *FeishuTextBody    `json:"heading2,omitempty"`
	Heading3  *FeishuTextBody    `json:"heading3,omitempty"`
	Heading4  *FeishuTextBody    `json:"heading4,omitempty"`
	Heading5  *FeishuTextBody    `json:"heading5,omitempty"`
	Heading6  *FeishuTextBody    `json:"heading6,omitempty"`
	Heading7  *FeishuTextBody    `json:"heading7,omitempty"`
	Heading8  *FeishuTextBody    `json:"heading8,omitempty"`
	Heading9  *FeishuTextBody    `json:"heading9,omitempty"`
	Bullet    *FeishuTextBody    `json:"bullet,omitempty"`
	Ordered   *FeishuTextBody    `json:"ordered,omitempty"`
	Code      *FeishuTextBody    `json:"code,omitempty"`
	Quote     *FeishuTextBody    `json:"quote,omitempty"`
	Todo      *FeishuTextBody    `json:"todo,omitempty"`
	Callout   *FeishuCalloutBody `json:"callout,omitempty"`
	Table     *FeishuTableBody   `json:"table,omitempty"`
}

// FeishuTextBody holds rich text elements and block style metadata.
type FeishuTextBody struct {
	Style    *FeishuBlockStyle `json:"style,omitempty"`
	Elements []FeishuElement   `json:"elements,omitempty"`
}

// FeishuBlockStyle holds style fields such as todo done state and code language ID.
type FeishuBlockStyle struct {
	Done     bool   `json:"done,omitempty"`
	Language int    `json:"language,omitempty"`
	LangName string `json:"language_name,omitempty"`
}

// FeishuElement is one inline rich-text run or mention within a Feishu text block.
type FeishuElement struct {
	TextRun     *FeishuTextRun     `json:"text_run,omitempty"`
	MentionUser *FeishuMentionUser `json:"mention_user,omitempty"`
	MentionDoc  *FeishuMentionDoc  `json:"mention_doc,omitempty"`
	Equation    *FeishuEquation    `json:"equation,omitempty"`
}

type FeishuTextRun struct {
	Content          string                `json:"content"`
	TextElementStyle *FeishuTextElemStyle  `json:"text_element_style,omitempty"`
}

type FeishuTextElemStyle struct {
	Bold          bool        `json:"bold,omitempty"`
	Italic        bool        `json:"italic,omitempty"`
	Strikethrough bool        `json:"strikethrough,omitempty"`
	InlineCode    bool        `json:"inline_code,omitempty"`
	Link          *FeishuLink `json:"link,omitempty"`
}

type FeishuLink struct {
	URL string `json:"url"`
}

type FeishuMentionUser struct {
	UserID string `json:"user_id"`
}

type FeishuMentionDoc struct {
	Title string `json:"title"`
	URL   string `json:"url"`
}

type FeishuEquation struct {
	Content string `json:"content"`
}

type FeishuCalloutBody struct {
	EmojiID string `json:"emoji_id,omitempty"`
}

type FeishuTableBody struct {
	Cells    []string             `json:"cells,omitempty"`
	Property *FeishuTableProperty `json:"property,omitempty"`
}

type FeishuTableProperty struct {
	RowSize    int `json:"row_size"`
	ColumnSize int `json:"column_size"`
}

var feishuCodeLanguages = map[int]string{
	1:  "text",
	7:  "bash",
	10: "c",
	11: "cpp",
	12: "csharp",
	22: "go",
	24: "html",
	28: "json",
	29: "java",
	30: "javascript",
	39: "markdown",
	49: "python",
	53: "rust",
	56: "sql",
	60: "shell",
	63: "typescript",
	67: "yaml",
}

// FeishuBlocksToMarkdown converts Feishu Docx v1 blocks into structured Markdown
// covering page, heading1-9, text, bullet, ordered, code, quote, todo, callout, divider, and table/table_cell.
func FeishuBlocksToMarkdown(fallbackTitle string, blocks []FeishuBlock) string {
	if len(blocks) == 0 {
		t := strings.TrimSpace(fallbackTitle)
		if t == "" {
			return ""
		}
		return "# " + t + "\n"
	}

	byID := make(map[string]FeishuBlock, len(blocks))
	for _, b := range blocks {
		if b.BlockID != "" {
			byID[b.BlockID] = b
		}
	}

	// Locate root page block if present.
	var rootID string
	for _, b := range blocks {
		if b.BlockType == FeishuBlockPage && b.BlockID != "" {
			rootID = b.BlockID
			break
		}
	}

	visited := make(map[string]bool, len(blocks))
	sections := make([]string, 0, len(blocks))

	var renderBlock func(b FeishuBlock)
	renderBlock = func(b FeishuBlock) {
		if b.BlockID != "" {
			if visited[b.BlockID] {
				return
			}
			visited[b.BlockID] = true
		}

		switch b.BlockType {
		case FeishuBlockPage:
			title := strings.TrimSpace(renderElements(b.Page))
			if title == "" {
				title = strings.TrimSpace(fallbackTitle)
			}
			if title != "" {
				sections = append(sections, "# "+title)
			}
			for _, childID := range b.Children {
				if child, ok := byID[childID]; ok {
					renderBlock(child)
				}
			}

		case FeishuBlockHeading1, FeishuBlockHeading2, FeishuBlockHeading3,
			FeishuBlockHeading4, FeishuBlockHeading5, FeishuBlockHeading6,
			FeishuBlockHeading7, FeishuBlockHeading8, FeishuBlockHeading9:
			level := b.BlockType - FeishuBlockHeading1 + 1
			if level > 6 {
				level = 6
			}
			body := headingBody(b)
			txt := strings.TrimSpace(renderElements(body))
			if txt != "" {
				sections = append(sections, strings.Repeat("#", level)+" "+txt)
			}

		case FeishuBlockText:
			txt := strings.TrimSpace(renderElements(b.Text))
			if txt != "" {
				sections = append(sections, txt)
			}

		case FeishuBlockBullet:
			txt := strings.TrimSpace(renderElements(b.Bullet))
			if txt != "" {
				sections = append(sections, "- "+txt)
			}

		case FeishuBlockOrdered:
			txt := strings.TrimSpace(renderElements(b.Ordered))
			if txt != "" {
				sections = append(sections, "1. "+txt)
			}

		case FeishuBlockTodo:
			txt := strings.TrimSpace(renderElements(b.Todo))
			if txt != "" {
				box := "[ ]"
				if b.Todo != nil && b.Todo.Style != nil && b.Todo.Style.Done {
					box = "[x]"
				}
				sections = append(sections, "- "+box+" "+txt)
			}

		case FeishuBlockCode:
			lang := ""
			if b.Code != nil && b.Code.Style != nil {
				if strings.TrimSpace(b.Code.Style.LangName) != "" {
					lang = strings.TrimSpace(b.Code.Style.LangName)
				} else if name, ok := feishuCodeLanguages[b.Code.Style.Language]; ok {
					lang = name
				}
			}
			codeBody := strings.Trim(renderPlainElements(b.Code), "\r\n")
			sections = append(sections, fmt.Sprintf("```%s\n%s\n```", lang, codeBody))

		case FeishuBlockQuote:
			txt := strings.TrimSpace(renderElements(b.Quote))
			if txt != "" {
				sections = append(sections, quoteLines(txt))
			}

		case FeishuBlockCallout:
			var lines []string
			for _, childID := range b.Children {
				if child, ok := byID[childID]; ok {
					visited[childID] = true
					cText := strings.TrimSpace(extractBlockInlineText(child, byID, visited))
					if cText != "" {
						lines = append(lines, cText)
					}
				}
			}
			if len(lines) > 0 {
				sections = append(sections, quoteLines("**NOTE**: "+strings.Join(lines, "\n")))
			}

		case FeishuBlockDivider:
			sections = append(sections, "---")

		case FeishuBlockTable:
			tbl := renderFeishuTable(b, byID, visited)
			if tbl != "" {
				sections = append(sections, tbl)
			}

		case FeishuBlockTableCell:
			// Rendered by parent Table block; skip standalone.
			return
		}
	}

	if rootID != "" {
		renderBlock(byID[rootID])
	}
	// Render any blocks not attached to root children (e.g. flat block lists without explicit page children).
	for _, b := range blocks {
		if b.BlockType == FeishuBlockTableCell {
			continue
		}
		if b.BlockID != "" && visited[b.BlockID] {
			continue
		}
		if b.ParentID != "" {
			if parent, ok := byID[b.ParentID]; ok && (parent.BlockType == FeishuBlockTableCell || parent.BlockType == FeishuBlockCallout) {
				continue
			}
		}
		renderBlock(b)
	}

	out := strings.TrimSpace(strings.Join(sections, "\n\n"))
	title := strings.TrimSpace(fallbackTitle)
	if title != "" && !strings.HasPrefix(out, "# ") {
		if out == "" {
			return "# " + title + "\n"
		}
		return "# " + title + "\n\n" + out + "\n"
	}
	if out == "" {
		return ""
	}
	return out + "\n"
}

func headingBody(b FeishuBlock) *FeishuTextBody {
	switch b.BlockType {
	case FeishuBlockHeading1:
		return b.Heading1
	case FeishuBlockHeading2:
		return b.Heading2
	case FeishuBlockHeading3:
		return b.Heading3
	case FeishuBlockHeading4:
		return b.Heading4
	case FeishuBlockHeading5:
		return b.Heading5
	case FeishuBlockHeading6:
		return b.Heading6
	case FeishuBlockHeading7:
		return b.Heading7
	case FeishuBlockHeading8:
		return b.Heading8
	case FeishuBlockHeading9:
		return b.Heading9
	default:
		return b.Text
	}
}

func renderFeishuTable(b FeishuBlock, byID map[string]FeishuBlock, visited map[string]bool) string {
	if b.Table == nil || b.Table.Property == nil {
		return ""
	}
	rows := b.Table.Property.RowSize
	cols := b.Table.Property.ColumnSize
	if rows <= 0 || cols <= 0 || len(b.Table.Cells) == 0 {
		return ""
	}

	grid := make([][]string, rows)
	for r := 0; r < rows; r++ {
		grid[r] = make([]string, cols)
		for c := 0; c < cols; c++ {
			idx := r*cols + c
			if idx >= len(b.Table.Cells) {
				continue
			}
			cellID := b.Table.Cells[idx]
			visited[cellID] = true
			cellBlock, ok := byID[cellID]
			if !ok {
				continue
			}
			var parts []string
			for _, childID := range cellBlock.Children {
				visited[childID] = true
				if child, exists := byID[childID]; exists {
					txt := strings.TrimSpace(extractBlockInlineText(child, byID, visited))
					if txt != "" {
						parts = append(parts, txt)
					}
				}
			}
			cellText := strings.Join(parts, " ")
			cellText = strings.ReplaceAll(cellText, "\n", " ")
			cellText = strings.ReplaceAll(cellText, "|", `\|`)
			grid[r][c] = cellText
		}
	}

	sep := make([]string, cols)
	for i := range sep {
		sep[i] = "---"
	}
	var out strings.Builder
	out.WriteString("| " + strings.Join(grid[0], " | ") + " |")
	out.WriteString("\n| " + strings.Join(sep, " | ") + " |")
	for r := 1; r < rows; r++ {
		out.WriteString("\n| " + strings.Join(grid[r], " | ") + " |")
	}
	return out.String()
}

func extractBlockInlineText(b FeishuBlock, byID map[string]FeishuBlock, visited map[string]bool) string {
	switch b.BlockType {
	case FeishuBlockText:
		return renderElements(b.Text)
	case FeishuBlockBullet:
		return renderElements(b.Bullet)
	case FeishuBlockOrdered:
		return renderElements(b.Ordered)
	case FeishuBlockTodo:
		return renderElements(b.Todo)
	case FeishuBlockQuote:
		return renderElements(b.Quote)
	case FeishuBlockCode:
		return renderPlainElements(b.Code)
	case FeishuBlockHeading1, FeishuBlockHeading2, FeishuBlockHeading3,
		FeishuBlockHeading4, FeishuBlockHeading5, FeishuBlockHeading6,
		FeishuBlockHeading7, FeishuBlockHeading8, FeishuBlockHeading9:
		return renderElements(headingBody(b))
	default:
		var parts []string
		for _, cid := range b.Children {
			visited[cid] = true
			if child, ok := byID[cid]; ok {
				if t := strings.TrimSpace(extractBlockInlineText(child, byID, visited)); t != "" {
					parts = append(parts, t)
				}
			}
		}
		return strings.Join(parts, " ")
	}
}

func renderElements(body *FeishuTextBody) string {
	if body == nil || len(body.Elements) == 0 {
		return ""
	}
	var b strings.Builder
	for _, el := range body.Elements {
		switch {
		case el.TextRun != nil:
			txt := el.TextRun.Content
			if txt == "" {
				continue
			}
			st := el.TextRun.TextElementStyle
			if st != nil {
				if st.InlineCode {
					txt = "`" + txt + "`"
				} else {
					if st.Bold {
						txt = "**" + txt + "**"
					}
					if st.Italic {
						txt = "*" + txt + "*"
					}
					if st.Strikethrough {
						txt = "~~" + txt + "~~"
					}
				}
				if st.Link != nil && strings.TrimSpace(st.Link.URL) != "" {
					txt = "[" + txt + "](" + strings.TrimSpace(st.Link.URL) + ")"
				}
			}
			b.WriteString(txt)
		case el.MentionDoc != nil:
			title := strings.TrimSpace(el.MentionDoc.Title)
			if el.MentionDoc.URL != "" {
				if title == "" {
					title = el.MentionDoc.URL
				}
				b.WriteString("[" + title + "](" + el.MentionDoc.URL + ")")
			} else if title != "" {
				b.WriteString(title)
			}
		case el.MentionUser != nil:
			if el.MentionUser.UserID != "" {
				b.WriteString("@" + el.MentionUser.UserID)
			}
		case el.Equation != nil:
			if el.Equation.Content != "" {
				b.WriteString("$" + strings.TrimSpace(el.Equation.Content) + "$")
			}
		}
	}
	return b.String()
}

func renderPlainElements(body *FeishuTextBody) string {
	if body == nil {
		return ""
	}
	var b strings.Builder
	for _, el := range body.Elements {
		if el.TextRun != nil {
			b.WriteString(el.TextRun.Content)
		}
	}
	return b.String()
}

func quoteLines(raw string) string {
	lines := strings.Split(strings.TrimSpace(raw), "\n")
	for i, l := range lines {
		lines[i] = "> " + strings.TrimSpace(l)
	}
	return strings.Join(lines, "\n")
}
