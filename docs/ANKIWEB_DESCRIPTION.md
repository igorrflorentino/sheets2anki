# Sheets2Anki: Google Sheets to Anki + AI Integration

**Create flashcards in Google Sheets and sync them to Anki. Now with AI support!**

Stop wasting time creating cards one by one. Use the power of spreadsheets to manage your study material.

## 🚀 Key Features

*   **Bulk Creation:** Write hundreds of cards as fast as you can type.
*   **🤖 AI Integration:** Use **Gemini**, **Claude**, or **OpenAI** to get explanations directly in your cards.
*   **Collaboration:** Work with friends or students on the same spreadsheet.
*   **Smart Sync:** Cards are automatically organized into subdecks (Topic > Subtopic).
*   **Rich Media:** Supports HTML, Images, and Videos (YouTube/Vimeo).
*   **Cloze Support:** Automatically detects `{{c1::cloze}}` cards.

## ⚡ Quick Start

1.  **Get the Template:** [Click here to copy the Official Google Sheet Template](https://docs.google.com/spreadsheets/d/1N-Va4ZzLUJBsD6wBaOkoeFTE6EnbZdaPBB88FYl2hrs/edit?usp=sharing).
2.  **Connect:**
    *   In Sheets: `Share` -> `Anyone with the link can view` -> Copy Link.
    *   In Anki: `Tools` -> `Sheets2Anki` -> `Add New Remote Deck` -> Paste Link.
3.  **Choose the students:** If you fill in the `STUDENTS` column, press `Ctrl+Shift+G`, click `Auto-Discover Students`, and select whose cards you want.
4.  **Sync:** Press `Ctrl+Shift+S` to bring your cards into Anki.

## 📋 How it Works

Simply fill in the columns in the spreadsheet:
- **ID**: Unique identifier for updates. Do not change it. | `Q101`
- **STUDENTS** (optional): List of students who want to learn the information. | `Igor, Isabelle, Jack`
- **SYNC**: Mark the checkbox to sync this row. | `TRUE`
- **QUESTION**: The front of your flashcard. | `Capital of France?`
- **ANSWER**: The back of your flashcard. | `Paris`

The add-on handles the rest, creating beautiful, organized notes in your collection.

---
*Support the project on GitHub: [igorrflorentino/sheets2anki](https://rb.gy/z4z9cb)*

📸 ScreenShots

<img src="https://igorflorentino.notion.site/image/attachment%3A34b4181a-7e5f-4845-aa46-f46d70882caf%3Aimage.png?table=block&id=2efc60fb-3356-8000-b471-d9f9922f82a2&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1360&userId=&cache=v2" width="80%">

<img src="https://igorflorentino.notion.site/image/attachment%3A6474fa0d-2741-426e-853b-c786b9be9b00%3Aimage.png?table=block&id=2eec60fb-3356-802b-8fea-ddb0c56fb29c&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1420&userId=&cache=v2" width="80%">

<img src="https://igorflorentino.notion.site/image/attachment%3A1d0ade0b-ab0a-4b11-9e39-0db0562ba48f%3Aimage.png?table=block&id=2eec60fb-3356-80bd-834c-ecaf59d35027&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1420&userId=&cache=v2" width="80%">

<img src="https://igorflorentino.notion.site/image/attachment%3A2c051dc4-c787-4e4f-9358-af54395abac0%3Aimage.png?table=block&id=2eec60fb-3356-803f-8512-e358eea04386&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1420&userId=&cache=v2" width="80%">

<img src="https://igorflorentino.notion.site/image/attachment%3A6426f9ea-6ccb-4800-84f1-6cc3c85eb889%3Aimage.png?table=block&id=2efc60fb-3356-807c-a800-caa0c38b2bf0&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1360&userId=&cache=v2" width="80%">

<img src="https://igorflorentino.notion.site/image/attachment%3Ab0be78ac-bfdc-402d-bc62-173d03010a1b%3Aimage.png?table=block&id=2efc60fb-3356-80f9-8d96-ee2f0e42dd33&spaceId=fae2128c-75dd-48a0-a7ba-d31345199f23&width=1360&userId=&cache=v2" width="80%">

👇 Full documentation and Instruction Manual

[--> GitHub Page <--](https://rb.gy/z4z9cb)
