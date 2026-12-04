"""Administrative commands for email indexing."""
import argparse
import logging

from sqlalchemy import select

from .database import SessionLocal, User, Account
from .services.vector_service import index_emails


def main():
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser(
        "index-emails",
        help="Resumably index consented, already-synced emails with local FastEmbed",
    )
    index.add_argument("--user-id", type=int)
    index.add_argument("--account-id", type=int)
    index.add_argument("--force", action="store_true", help="Re-embed unchanged email content")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        if args.account_id is not None:
            account = db.get(Account, args.account_id)
            if not account:
                parser.error(f"Account {args.account_id} does not exist")
            if args.user_id is not None and account.user_id != args.user_id:
                parser.error("The account does not belong to the specified user")
            users = [db.get(User, account.user_id)]
        elif args.user_id is not None:
            user = db.get(User, args.user_id)
            if not user:
                parser.error(f"User {args.user_id} does not exist")
            users = [user]
        else:
            users = list(db.scalars(select(User).where(User.ai_consent == True).order_by(User.id)))

        for user in users:
            if not user.ai_consent:
                print(f"Skipped user_id={user.id}: AI consent is disabled")
                continue
            result = index_emails(
                db,
                user,
                account_id=args.account_id,
                force=args.force,
            )
            print(
                f"user_id={user.id} indexed={result['indexed']} "
                f"skipped={result['skipped']}"
            )


if __name__ == "__main__":
    main()
