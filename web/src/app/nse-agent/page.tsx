import { NseAgentView } from "@/components/nse-agent";
import { Page } from "@/components/ui/kit";

export const metadata = { title: "NSE agent · TradingBot" };

export default function NseAgentPage() {
  return (
    <Page wide>
      <NseAgentView />
    </Page>
  );
}
