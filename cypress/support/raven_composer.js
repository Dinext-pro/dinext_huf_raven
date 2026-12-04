const part = encodeURIComponent;
const actions = '[role="menuitem"], button';
const message = (id) => cy.get('[data-message-id="' + id + '"]');
const editorSelector = '[data-raven-editor] .ProseMirror[contenteditable="true"]';
const sendSelector = [
    "Send message", "Send message silently", "Отправить сообщение", "Отправить без уведомления",
].map((label) => 'button[aria-label="' + label + '"]').join(", ");
const editor = (thread = false) => {
    const visible = cy.get(editorSelector).filter(":visible");
    if (!thread) return visible.first();
    // Desktop renders both composers. The thread is in the right-hand pane.
    return visible.should("have.length", 2).then((editors) => {
        const right = [...editors].sort((a, b) => b.getBoundingClientRect().left - a.getBoundingClientRect().left)[0];
        return cy.wrap(right);
    });
};
const submit = (thread = false) => editor(thread).closest("form").find(sendSelector).filter(":visible")
    .first().should("be.enabled").click();


const watchComposer = () => cy.intercept("POST", "**/api/method/raven.api.raven_message.send_message_with_attachments")
    .as("composerSend");

const sendComposer = (thread = false) => {
    submit(thread);
    return cy.wait("@composerSend").then(({ response }) => {
        expect(response.statusCode).to.equal(200);
        return response.body.message.at(-1);
    });
};

export { part, actions, message, editorSelector, editor, watchComposer, sendComposer };
