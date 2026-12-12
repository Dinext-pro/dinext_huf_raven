import { actions, editor, message, part, sendComposer, watchComposer } from "../support/raven_composer";

const corporate = Cypress.env("corporate");
const ask = (text, mention = false) => {
    if (mention) {
        editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
        cy.contains("button", fixture.botLabel).filter(":visible").last().click();
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
    }
    editor().click().then(($editor) => {
        $editor[0].ownerDocument.execCommand("insertText", false, (mention ? " " : "") + text);
    });
    return sendComposer();
};

let fixture;
const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
const marker = "__TEST_SCENARIO__:TEST_TEXT ";
const aiList = () => {
    cy.visit("/raven/threads");
    cy.contains('[role="tab"]', "AI Agents").click();
};

describe("Raven AI threads", () => {
    before(() => cy.task("assistantFixture", null, { log: false }).then((data) => { fixture = data; }));
    beforeEach(watchComposer);

    it("finds the original Huf thread via is:mine and continues there without a second mention", () => {
        cy.login(0);
        cy.visit(channel());
        const code = "RAVQA" + fixture.tag.slice(0, 7);
        ask((corporate ? "Ответь только словом ГОТОВО. Проверка " : marker) + code, true).then((source) => {
            cy.task("assistantReceipt", { source: source.name }).its("replyChannel").should("eq", fixture.channel);
            message(source.name).scrollIntoView().rightclick();
            cy.contains(actions, /^Create thread$/).filter(":visible").last().click();
            cy.location("pathname").should("include", "/thread/" + part(source.name));
            aiList();
            cy.get('input[placeholder="Search threads..."]').type("is:mine " + code);
            cy.contains(code).should("be.visible");
            cy.screenshot("ai-agents-search", { capture: "viewport" });
            cy.contains(code).click();
            cy.location("pathname").should("include", "/threads/" + part(source.name));
            cy.get('[data-testid="raven-agent-chat"]').should("be.visible");
            ask(corporate ? "Ответь только словом ГОТОВО" : marker + "followup").then((next) => {
                expect(next.channel_id).to.equal(source.name);
                cy.task("assistantReceipt", { source: next.name }).then((receipt) => {
                    expect(receipt.replyChannel).to.equal(source.name);
                    expect(receipt.runStatus).to.equal("Success");
                    cy.get(".text-shimmer").should("not.exist");
                    message(receipt.reply).should("exist");
                });
            });
        });
    });

    it("lists readable discussions for a colleague without adding them to their own requests", () => {
        cy.viewport(390, 844);
        cy.login(1);
        aiList();
        const code = "RAVQA" + fixture.tag.slice(0, 7);
        cy.get('input[placeholder="Search threads..."]').type(code);
        cy.contains(code).should("be.visible");
        cy.get('input[placeholder="Search threads..."]').clear().type("is:mine " + code);
        cy.contains("No matching threads").should("be.visible");
        cy.contains(code).should("not.exist");
        cy.contains('[role="tab"]', "Participating").click();
        cy.contains('[role="tab"]', "Other").click();
        cy.contains('[role="tab"]', "Other").should("have.attr", "aria-selected", "true");
    });
});
