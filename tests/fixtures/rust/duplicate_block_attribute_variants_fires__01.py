def cmd_work(command, args):
    if args.requeue:
        return command.requeue(args.requeue)
    if args.plan:
        return command.plan(args.batch)
    if args.batch:
        return command.reconcile(args.batch)
    if args.watch:
        return command.watch(args.watch)
    return command.sweep()
