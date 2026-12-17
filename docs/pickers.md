# Who answers: three buttons (same in highflowlab and samplepick)

Asked for on 2026-12-17: an account button, a model button, and a separate room member button. With a
member picked, the account button goes back to answering with an account (A), and the model button
changes that member's model.

| State | Account button | Model button | Member button |
|---|---|---|---|
| An account picked | `<account> ▾`, lit; menu of signed-in accounts (current model beside each); picking one answers with it | `<model> ▾`, lit; that account's models | `房間成員 ▾`; menu of the room's members (offline ones say so); hidden without a room |
| A room member picked | last account, not lit; picking one goes back to answering with an account | lit. A background member (the room runs it, `background` true): its model (`帳號預設` when none), menu of its login's models, `room model` changes it, 「下一輪開始用」. A conversation someone opened in a window: `在它自己的視窗裡選`, greyed, title says to use /model in its window | `@<member> ▾`, lit |
| This page's conversation is in the room, online | its account; same-vendor accounts switch the conversation's login (resume) with the model shown beside that account in the menu; the other vendor's are greyed with the reason | the conversation's model; picking one re-adopts it in the room with that model | `@<member> ▾`, lit |
| This page's conversation is in the room, offline | its account; another vendor takes it out of the room and starts a new conversation | as above | as above |
| The agent is answering | every button refuses with 「它還在回，等回完再換」 | same | same |

No accounts signed in: the account and model buttons are greyed and say so.
