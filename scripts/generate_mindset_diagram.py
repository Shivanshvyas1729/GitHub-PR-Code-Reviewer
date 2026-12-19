import os
import matplotlib.pyplot as plt
import matplotlib.patches as patches

def create_clean_diagram():
    # Spacious 18 x 14 figure with 200 DPI
    fig, ax = plt.subplots(figsize=(18, 14), dpi=200)
    fig.patch.set_facecolor('#0b0f19')  # Deep sleek dark background
    ax.set_facecolor('#0b0f19')
    ax.set_xlim(0, 18)
    ax.set_ylim(0, 14)
    ax.axis('off')

    # Main Header
    ax.text(9, 13.3, "THE KUBERNETES DEVELOPER MINDSET", 
            fontsize=26, fontweight='bold', color='#f8fafc', ha='center', va='center', family='sans-serif')
    ax.text(9, 12.75, "4-Question Decision Framework: Ask these in order for ANY component or project", 
            fontsize=14, color='#94a3b8', ha='center', va='center', family='sans-serif')

    cards = [
        {
            "num": "01",
            "title": "Question 1: What code needs to run?",
            "subtitle": "Determine Process Lifecycle & Execution Model",
            "accent": "#38bdf8",  # Sky Blue
            "badge_bg": "#0284c7",
            "y": 10.2,
            "rows": [
                ("• Runs forever as a continuous service (FastAPI, Webhook)", "➔  DEPLOYMENT", "apps/v1", "#38bdf8"),
                ("• Runs once to completion and stops (Alembic DB migration)", "➔  JOB", "batch/v1", "#38bdf8"),
                ("• Runs on a repeating schedule (Nightly RAGAS evaluation)", "➔  CRONJOB", "batch/v1", "#38bdf8"),
            ]
        },
        {
            "num": "02",
            "title": "Question 2: What configuration does it need?",
            "subtitle": "Decouple Configuration & Secure Credentials (12-Factor App)",
            "accent": "#f59e0b",  # Amber
            "badge_bg": "#d97706",
            "y": 7.3,
            "rows": [
                ("• Public settings, hostnames, port numbers, URLs", "➔  CONFIGMAP", "v1", "#fbbf24"),
                ("• Passwords, API tokens, GitHub RSA private keys", "➔  SECRET", "v1 (stringData)", "#fbbf24"),
                ("• Persistent stateful disk storage across restarts", "➔  PVC", "v1", "#fbbf24"),
            ]
        },
        {
            "num": "03",
            "title": "Question 3: How do other services reach it?",
            "subtitle": "Establish Networking Scope & Traffic Routing",
            "accent": "#10b981",  # Emerald Green
            "badge_bg": "#059669",
            "y": 4.4,
            "rows": [
                ("• Internal service-to-service inside private cluster", "➔  SERVICE", "type: ClusterIP (v1)", "#34d399"),
                ("• Public internet traffic (Developers, GitHub webhooks)", "➔  INGRESS", "AWS ALB Controller", "#34d399"),
                ("• Direct external port for quick testing / debugging", "➔  NODEPORT", "type: NodePort (v1)", "#34d399"),
            ]
        },
        {
            "num": "04",
            "title": "Question 4: How do we keep it healthy & stable?",
            "subtitle": "Self-Healing, Resource Guarantees & Autoscaling",
            "accent": "#a855f7",  # Purple
            "badge_bg": "#9333ea",
            "y": 1.5,
            "rows": [
                ("• Automatically restart pod if application deadlocks", "➔  livenessProbe", "GET /health (HTTP)", "#c084fc"),
                ("• Do not route HTTP traffic until warmup completes", "➔  readinessProbe", "GET /health (HTTP)", "#c084fc"),
                ("• Guaranteed CPU/RAM vs maximum burst ceiling", "➔  resources", "requests & limits", "#c084fc"),
            ]
        }
    ]

    for idx, card in enumerate(cards):
        cy = card["y"]
        card_h = 2.35
        card_w = 16.4
        card_x = 0.8

        # Card Outer Box
        box = patches.FancyBboxPatch(
            (card_x, cy - 0.2), card_w, card_h,
            boxstyle="round,pad=0.08,rounding_size=0.25",
            facecolor='#1e293b',
            edgecolor=card["accent"],
            linewidth=2.0,
            zorder=2
        )
        ax.add_patch(box)

        # Left Column: Badge, Title, Subtitle
        # Number Badge
        badge = patches.FancyBboxPatch(
            (card_x + 0.4, cy + 1.25), 0.9, 0.65,
            boxstyle="round,pad=0.05,rounding_size=0.15",
            facecolor=card["badge_bg"],
            edgecolor=card["accent"],
            linewidth=1.2,
            zorder=3
        )
        ax.add_patch(badge)
        ax.text(card_x + 0.85, cy + 1.57, card["num"], fontsize=15, fontweight='bold', color='#ffffff',
                ha='center', va='center', family='sans-serif', zorder=4)

        # Title & Subtitle on the left
        ax.text(card_x + 1.55, cy + 1.62, card["title"], fontsize=16, fontweight='bold', color='#f8fafc',
                ha='left', va='center', family='sans-serif', zorder=4)
        ax.text(card_x + 1.55, cy + 1.25, card["subtitle"], fontsize=11, color='#94a3b8',
                ha='left', va='center', family='sans-serif', zorder=4)

        # Divider between Header and Rows (Horizontal bar)
        ax.plot([card_x + 0.4, card_x + card_w - 0.4], [cy + 1.05, cy + 1.05], color='#334155', linewidth=1.2, zorder=3)

        # 3 Rows stacked vertically - NO OVERLAPPING POSSIBLE!
        row_y_offsets = [0.72, 0.36, 0.0]
        for (desc, target, api_note, color), ry in zip(card["rows"], row_y_offsets):
            curr_y = cy + ry
            # Left: Description condition
            ax.text(card_x + 0.6, curr_y, desc, fontsize=11.5, color='#e2e8f0', fontweight='normal',
                    ha='left', va='center', family='sans-serif', zorder=4)
            # Center: Target K8s Object
            ax.text(card_x + 10.2, curr_y, target, fontsize=13, fontweight='bold', color=color,
                    ha='left', va='center', family='sans-serif', zorder=4)
            # Right: API group / type
            ax.text(card_x + 13.8, curr_y, f"[{api_note}]", fontsize=10.5, color='#94a3b8',
                    ha='left', va='center', family='monospace', zorder=4)

        # Down arrow connecting to next card
        if idx < 3:
            ax.annotate('', xy=(9, cy - 0.22), xytext=(9, cy - 0.55),
                        arrowprops=dict(facecolor='#64748b', edgecolor='none', width=2.5, headwidth=8),
                        zorder=5)

    plt.tight_layout()

    out1 = 'assets/k8s_developer_mindset_flowchart.png'
    out2 = 'docs/assets/k8s_developer_mindset_flowchart.png'

    plt.savefig(out1, dpi=200, bbox_inches='tight', facecolor=fig.get_facecolor(), edgecolor='none')
    plt.savefig(out2, dpi=200, bbox_inches='tight', facecolor=fig.get_facecolor(), edgecolor='none')
    plt.close(fig)

    print("Regenerated clean diagram with ZERO text overlapping!")

if __name__ == '__main__':
    create_clean_diagram()
