import RelayHostKit
import SwiftUI

/// Claude's Markdown, drawn block by block with native text: inline styles from `AttributedString`, and lists,
/// headings, quotes and code laid out here.
struct MarkdownView: View {
    let text: String

    var body: some View {
        let blocks = Markdown.blocks(text)
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { index, block in
                BlockView(block: block)
                    .padding(.top, index == 0 ? 0 : Self.gap(after: blocks[index - 1], before: block))
            }
        }
        .font(Theme.body)
        .lineSpacing(4)
        .foregroundStyle(Theme.primary)
        .textSelection(.enabled)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Items of one list sit close; everything else gets a paragraph's room, and headings a little more.
    private static func gap(after previous: MarkdownBlock, before block: MarkdownBlock) -> CGFloat {
        switch (previous, block) {
        case (.listItem, .listItem): 6
        case (_, .heading): 18
        case (.heading, _): 8
        default: 12
        }
    }
}

private struct BlockView: View {
    let block: MarkdownBlock

    var body: some View {
        switch block {
        case .paragraph(let text):
            Text(Self.inline(text)).fixedSize(horizontal: false, vertical: true)
        case .heading(let level, let text):
            Text(Self.inline(text))
                .font(.system(size: level == 1 ? 17 : level == 2 ? 15 : 14, weight: .semibold))
                .fixedSize(horizontal: false, vertical: true)
        case .listItem(let marker, let text, let indent):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(marker == "•" ? "•" : marker)
                    .monospacedDigit()
                    .foregroundStyle(Theme.muted)
                    .frame(minWidth: 12, alignment: .trailing)
                Text(Self.inline(text)).fixedSize(horizontal: false, vertical: true)
            }
            .padding(.leading, CGFloat(indent) * 20 + 2)
        case .quote(let text):
            Text(Self.inline(text))
                .foregroundStyle(Theme.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.leading, 14)
                .overlay(alignment: .leading) {
                    Capsule().fill(Theme.hairline).frame(width: 3)
                }
        case .code(_, let text):
            ScrollView(.horizontal) {
                Text(text)
                    .font(Theme.code)
                    .lineSpacing(3)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)
            }
            .scrollIndicators(.never)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Theme.raised, in: .rect(cornerRadius: Theme.radiusCard - 2, style: .continuous))
        case .table(let lines):
            ScrollView(.horizontal) {
                Text(lines.joined(separator: "\n"))
                    .font(Theme.code)
                    .lineSpacing(3)
            }
            .scrollIndicators(.never)
        case .rule:
            Rectangle().fill(Theme.hairline).frame(height: 1).padding(.vertical, 4)
        }
    }

    /// Bold, italics, links and inline code; code in SF Mono on a faint fill.
    private static func inline(_ text: String) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace,
                                                              failurePolicy: .returnPartiallyParsedIfPossible)
        var string = (try? AttributedString(markdown: text, options: options)) ?? AttributedString(text)
        let code = string.runs.filter { $0.inlinePresentationIntent?.contains(.code) == true }.map(\.range)
        for range in code {
            string[range].font = .system(size: 13, design: .monospaced)
            string[range].backgroundColor = Theme.codeFill
        }
        return string
    }
}
