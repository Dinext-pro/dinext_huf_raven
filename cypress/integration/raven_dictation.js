import { part, message, editor, watchComposer, sendComposer } from "../support/raven_composer";

const runVoice = Cypress.env("corporate") && !Cypress.env("corporateChatOnly") ? describe : describe.skip;
const endpoint = "raven.api.conversation_extensions.";
const expected = /(?:проверка связи|голосовой ввод работает)/i;
const transcript = /Transcribe voice note|Расшифровать голосовое сообщение/;
const start = 'button[aria-label="Record voice note"], button[aria-label="Записать голосовое сообщение"]';
const stop = 'button[aria-label="Stop recording"], button[aria-label="Остановить запись"]';
const review = '[data-testid="raven-voice-draft-transcription"]';
const sendVoice = [
    "Send voice note", "Отправить голосовое сообщение", "Send message", "Отправить сообщение",
    "Send message silently", "Отправить без уведомления",
].map((label) => 'button[aria-label="' + label + '"]').join(", ");

function syntheticMicrophone(win, recording) {
    win.navigator.mediaDevices.getUserMedia = async () => {
        const context = new win.AudioContext();
        await context.resume();
        const bytes = Uint8Array.from(win.atob(recording), (char) => char.charCodeAt(0));
        const audio = await context.decodeAudioData(bytes.buffer);
        const destination = context.createMediaStreamDestination();
        const source = context.createBufferSource();
        source.buffer = audio;
        source.connect(destination);
        source.start(context.currentTime + 0.3);
        source.onended = () => {
            win.ravenAcceptanceClipFinished = true;
            win.setTimeout(() => context.close(), 2000);
        };
        return destination.stream;
    };
}

function record() {
    cy.get(start).filter(":visible").first().click();
    cy.get(stop).filter(":visible").should("be.visible");
    cy.window().its("ravenAcceptanceClipFinished", { timeout: 15000 }).should("eq", true);
    cy.get(stop).filter(":visible").first().click();
    cy.get(review).filter(":visible").should("be.visible");
}

runVoice("Corporate recognition of native Raven voice notes", () => {
    let fixture;
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);

    before(() => cy.task("assistantFixture", { language: "ru" }, { log: false }).then((value) => {
        expect(value.language).to.equal("ru");
        fixture = value;
    }));
    beforeEach(watchComposer);

    function openRecorder() {
        cy.login(0);
        cy.fixture("russian-dictation.wav", "base64").then((recording) => {
            cy.visit(channel(), {
                retryOnStatusCodeFailure: true,
                onBeforeLoad: (win) => syntheticMicrophone(win, recording),
            });
        });
    }

    it("recognizes a draft via SpeechKit, preserves an @mention, and waits for Send", () => {
        openRecorder();
        editor().click().type("@" + fixture.peerLabel.split(" ").at(-1));
        cy.contains("button", fixture.peerLabel).filter(":visible").last().click();
        editor().then(($editor) => $editor[0].ownerDocument.execCommand("insertText", false, " Начало проверки. "));
        record();
        cy.get(review).filter(":visible").first().contains("button", transcript).click();
        cy.get(review).filter(":visible").first().contains(expected, { timeout: 150000 }).should("be.visible");
        cy.get(review).filter(":visible").first().contains("button", /Insert into message|Вставить в сообщение/).click();
        editor().should("contain.text", "Начало проверки").invoke("text").should("match", expected);
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.peer);
        cy.get("@composerSend.all").should("have.length", 0);
        editor().type("{end} — исправлено");
        sendComposer().then((doc) => {
            expect(doc.content).to.match(expected).and.include("исправлено");
            message(doc.name).contains("исправлено").should("be.visible");
        });
    });

    it("publishes one Text reply under the recording that the other employee sees", () => {
        openRecorder();
        record();
        cy.get(sendVoice).filter(":visible").first().should("be.enabled").click();
        cy.wait("@composerSend").then(({ response }) => {
            expect(response.statusCode).to.equal(200);
            const source = response.body.message.find((row) => row.message_type === "Voice");
            expect(source.name).to.be.a("string");
            const row = () => cy.get('[data-media-root][data-message-id="' + source.name + '"]').closest("[data-message-row]");
            const nextMessage = () => row().parent().next("[data-message-id]", { timeout: 150000 });
            row().contains("button", transcript).click();
            nextMessage().contains(expected, { timeout: 150000 }).should("be.visible");
            cy.request({
                url: "/api/method/" + endpoint + "get_voice_transcription",
                qs: { message_id: source.name },
            }).its("body.message").then((result) => {
                expect(result.status).to.equal("done");
                expect(result.message).to.include({ message_type: "Text", linked_message: source.name });
                cy.login(1);
                cy.viewport("iphone-x");
                cy.visit(channel(), { retryOnStatusCodeFailure: true });
                nextMessage().should("have.attr", "data-message-id", result.reply_message);
                nextMessage().contains(expected).should("be.visible");
                cy.get('[data-message-id="' + result.reply_message + '"] [data-message-row]').should("have.length", 1);
            });
        });
    });

    it("checks Desk styles after a fresh sign-in", () => {
        cy.clearAllCookies();
        cy.clearAllLocalStorage();
        cy.then(() => Cypress.session.clearAllSavedSessions());
        cy.login(0);
        cy.visit("/app/dinext", { retryOnStatusCodeFailure: true });
        cy.location("pathname").should("eq", "/app/dinext");
        cy.get(".navbar", { timeout: 30000 }).filter(":visible").first().should("have.css", "display", "flex");
        cy.document().should((doc) => {
            const styles = [...doc.querySelectorAll('link[rel~="stylesheet"]')].filter((link) => !link.disabled);
            expect(styles.length).to.be.greaterThan(0);
            for (const link of styles) expect(link.sheet, link.href).to.exist;
            const css = doc.defaultView.performance.getEntriesByType("resource")
                .filter((entry) => new URL(entry.name).pathname.endsWith(".css"));
            expect(css.length).to.be.greaterThan(0);
            for (const entry of css) {
                if (entry.responseStatus) expect(entry.responseStatus, entry.name).to.be.lessThan(400);
            }
        });
    });

});
